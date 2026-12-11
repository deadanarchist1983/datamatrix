"""Label rendering, batch validation, and file export without UI dependencies."""
import csv
import io
import math
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from PIL import Image

import gs1_core as gs1


@dataclass(frozen=True)
class LabelOptions:
    width: float
    height: float
    dpi: int
    show_caption: bool


@dataclass(frozen=True)
class ExportOptions:
    format: str
    path: Path
    label: LabelOptions
    pdf_mode: str
    position: str
    margin: float
    gap: float


@dataclass(frozen=True)
class PdfLayout:
    page: tuple[float, float]
    label: tuple[float, float]
    columns: int
    rows: int
    origin: tuple[float, float]
    gap: float

    @property
    def capacity(self):
        return self.columns * self.rows

    def rectangle(self, slot):
        row, column = divmod(slot, self.columns)
        width, height = self.label
        x, top = self.origin
        return x + column * (width + self.gap), top - height - row * (height + self.gap), width, height


class ExportCancelled(Exception):
    """The user cancelled an export before the results were published."""


def import_codes(path: Path, read_list=gs1.read_code_list, normalize=gs1.normalize_code):
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1251")
    if path.suffix.lower() != ".csv":
        return read_list(text)

    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    items = []
    rows = csv.reader(io.StringIO(text, newline=""), dialect)
    for row in rows:
        if not row or not any(value.strip() for value in row):
            continue
        source = row[0].strip(" \t")
        if not items and source.casefold() in {"код", "код маркировки", "code", "datamatrix"}:
            continue
        caption = row[1].strip() if len(row) > 1 else ""
        items.append(gs1.BatchItem(rows.line_num, normalize(source), caption))
    return items


@lru_cache(maxsize=16384)
def _validate(code):
    ok, report, parts = gs1.validate_code(code, strict_gtin=True)
    return ok, tuple(report), parts


def verify_items(items):
    """Preserve 4.x validation and per-batch filename collision handling."""
    used_names = set()
    next_suffix = {}
    seen = set()
    duplicates = set()
    messages = []
    for index, item in enumerate(items):
        ok, report, item.parts = _validate(item.source_code)
        item.status = "Готов" if ok else "Ошибка"
        messages.append(report)
        if not ok:
            continue
        payload = gs1.build_expected_payload(item.source_code)
        if payload in seen:
            duplicates.add(index)
        seen.add(payload)
        if not item.caption.strip():
            item.caption = item.parts.serial

        base = gs1.safe_filename(f"{item.parts.gtin}_{item.parts.serial}")
        key = base.casefold()
        item.filename = base
        if key in used_names:
            suffix = next_suffix.get(key, 2)
            while f"{key}_{suffix}" in used_names:
                suffix += 1
            item.filename = f"{base}_{suffix}"
            next_suffix[key] = suffix + 1
        used_names.add(item.filename.casefold())
    return messages, duplicates


@lru_cache(maxsize=128)
def _verified_symbol(code):
    expected = gs1.build_expected_payload(code)
    symbol = gs1.generate_symbol(code, scale=4)
    decoded = gs1.decode_and_verify(symbol, expected)
    return symbol, decoded, expected


def render_symbol(item):
    return _verified_symbol(item.source_code)


def render_label(symbol: Image.Image, item, options: LabelOptions, dpi=None):
    return gs1.compose_label(
        symbol, options.width, options.height, options.dpi if dpi is None else dpi,
        item.caption.strip() or item.parts.serial, options.show_caption,
    )


def pdf_layout(options: ExportOptions):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm

    label_page = options.pdf_mode == gs1.PDF_MODES[0]
    grid = options.pdf_mode == gs1.PDF_MODES[2]
    margin = 0.0 if label_page else options.margin * mm
    gap = options.gap * mm if grid else 0.0
    label_width = options.label.width * mm
    label_height = options.label.height * mm
    page_width, page_height = (label_width, label_height) if label_page else A4
    available_width = page_width - 2 * margin
    available_height = page_height - 2 * margin
    if available_width <= 0 or available_height <= 0:
        raise ValueError("Поля листа не оставляют места для этикеток на A4.")
    columns = math.floor((available_width + gap) / (label_width + gap))
    rows = math.floor((available_height + gap) / (label_height + gap))
    if columns < 1 or rows < 1:
        raise ValueError("Этикетка не помещается на странице с выбранными полями.")
    if not grid:
        columns = rows = 1
    grid_width = columns * label_width + (columns - 1) * gap
    grid_height = rows * label_height + (rows - 1) * gap
    if options.position == gs1.PDF_POSITIONS[1]:
        origin = margin, page_height - margin
    elif options.position == gs1.PDF_POSITIONS[2]:
        origin = page_width - margin - grid_width, page_height - margin
    else:
        origin = (page_width - grid_width) / 2, (page_height + grid_height) / 2
    return PdfLayout((page_width, page_height), (label_width, label_height), columns, rows, origin, gap)


@dataclass(frozen=True)
class ExportResult:
    files: tuple[Path, ...]
    succeeded: int
    errors: tuple[tuple[int, str], ...]


def _checked_label(item, options):
    symbol, _, expected = render_symbol(item)
    label = render_label(symbol, item, options.label)
    if options.format == "ZPL":
        label = label.convert("1")
    gs1.decode_and_verify(label, expected)
    return label


def _publish(target_dir, sources):
    published = []
    try:
        for source in sources:
            identity = source.stat()
            suffix = 1
            while True:
                name = source.name if suffix == 1 else f"{source.stem}_{suffix}{source.suffix}"
                target = target_dir / name
                try:
                    # Windows rename refuses existing destinations. On Unix, link
                    # installs the complete staged file atomically without replacing.
                    if os.name == "nt":
                        os.rename(source, target)
                    else:
                        os.link(source, target)
                except FileExistsError:
                    suffix += 1
                else:
                    published.append((target, identity))
                    break
    except OSError as error:
        remaining = []
        for target, original in reversed(published):
            try:
                if os.path.samestat(target.stat(), original):
                    target.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                remaining.append(str(target))
        detail = f" Не удалось удалить: {', '.join(remaining)}." if remaining else ""
        raise OSError(f"Не удалось опубликовать экспорт: {error}.{detail}") from error
    return tuple(target for target, _ in published)


def export_labels(items, options: ExportOptions, update, cancelled, begin_commit=lambda: True):
    gs1.label_pixel_size(options.label.width, options.label.height, options.label.dpi)
    is_pdf = options.format == "PDF"
    target_dir = options.path.parent if is_pdf else options.path
    errors, staged = [], []
    succeeded = 0
    last_signal = 0.0
    with TemporaryDirectory(prefix=".gs1-export-", dir=target_dir) as folder:
        staging = Path(folder)
        if is_pdf:
            from reportlab.lib.utils import ImageReader
            from reportlab.pdfgen import canvas

            layout = pdf_layout(options)
            pdf = staging / options.path.name
            document = canvas.Canvas(str(pdf), pagesize=layout.page)
        for index, item in enumerate(items, 1):
            if cancelled():
                raise ExportCancelled()
            try:
                label = _checked_label(item, options)
            except (ValueError, RuntimeError, OSError) as error:
                errors.append((item.row_no, str(error)))
            else:
                if is_pdf:
                    slot = succeeded % layout.capacity
                    x, y, width, height = layout.rectangle(slot)
                    if min(x, y) < -1e-6 or x + width > layout.page[0] + 1e-6 or y + height > layout.page[1] + 1e-6:
                        raise ValueError("Этикетка выходит за границы PDF.")
                    if succeeded and slot == 0:
                        document.showPage()
                    document.drawImage(ImageReader(label), x, y, width, height)
                else:
                    path = staging / f"{item.filename}.{options.format.lower()}"
                    if options.format == "PNG":
                        label.save(path, "PNG", dpi=(options.label.dpi,) * 2)
                    else:
                        path.write_text(gs1.image_to_zpl(label, options.label.width,
                                                        options.label.height, options.label.dpi), encoding="ascii")
                    staged.append(path)
                succeeded += 1
                label.close()
            now = monotonic()
            if now - last_signal >= 0.1 or index == len(items):
                update(index)
                last_signal = now
        if is_pdf and succeeded:
            document.save()
            staged.append(pdf)
        if cancelled() or not begin_commit():
            raise ExportCancelled()
        files = _publish(target_dir, staged)
    return ExportResult(files, succeeded, tuple(errors))
