"""Bridge the existing Qt workers to the Rust desktop engine."""
import base64
import ctypes
import json
import os
from functools import lru_cache
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from PIL import Image

import gs1_core as gs1
from label_export import ExportCancelled, ExportOptions, ExportResult, LabelOptions, PdfLayout


_CALLBACK = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_uint32, ctypes.c_size_t)


def _call(library, operation, callback=None, **arguments):
    request = json.dumps({"operation": operation, **arguments}).encode()
    response = library.gs1_desktop_call(request, _CALLBACK(callback) if callback else _CALLBACK())
    try:
        result = json.loads(ctypes.string_at(response))
    finally:
        library.gs1_desktop_free(response)
    if "error" in result:
        raise ValueError(result["error"])
    return result["ok"]


@lru_cache(maxsize=1)
def initialize():
    packaged = getattr(sys, "_MEIPASS", None)
    root = Path(packaged or Path(__file__).resolve().parent) / "native"

    def path(key, basename):
        name = basename + ".dll" if os.name == "nt" else "lib" + basename + ".so"
        override = os.environ.get(key) if packaged is None else None
        return Path(override or root / name).resolve()

    library = ctypes.CDLL(str(path("PROJECTZ_RUST_LIBRARY", "projectz_gs1")))
    library.gs1_desktop_call.argtypes = [ctypes.c_char_p, _CALLBACK]
    library.gs1_desktop_call.restype = ctypes.c_void_p
    library.gs1_desktop_free.argtypes = [ctypes.c_void_p]
    library.gs1_desktop_free.restype = None
    info = _call(
        library, "init", encoder=str(path("PROJECTZ_ZINT_LIBRARY", "projectz_zint")),
        reader=str(path("PROJECTZ_ZXING_LIBRARY", "projectz_zxing")),
    )
    if info["version"] != gs1.APP_VERSION:
        raise RuntimeError(f"Ожидалось ядро {gs1.APP_VERSION}, загружено {info['version']}.")
    return library


def _item(item):
    return {"row_no": item.row_no, "source_code": item.source_code, "caption": item.caption}


def _label(options):
    return dict(width_mm=options.width, height_mm=options.height,
                dpi=options.dpi, show_caption=options.show_caption)


def _options(options):
    return {
        "format": options.format.lower(),
        "path": str(options.path.absolute()),
        "label": _label(options.label),
        "pdf_mode": ("label", "one_a4", "grid_a4")[gs1.PDF_MODES.index(options.pdf_mode)],
        "position": ("center", "upper_left", "upper_right")[gs1.PDF_POSITIONS.index(options.position)],
        "margin_mm": options.margin,
        "gap_mm": options.gap,
    }


def read_code_list(text):
    rows = _call(initialize(), "list", text=text)
    return [gs1.BatchItem(**row) for row in rows]


def verify_items(items):
    rows = _call(initialize(), "verify", items=[_item(item) for item in items])
    messages, duplicates = [], set()
    for index, (item, row) in enumerate(zip(items, rows, strict=True)):
        item.source_code = row["source_code"]
        report = row["report"]
        validation = report["validation"]
        item.status = "Готов" if validation["ok"] else "Ошибка"
        item.caption = report["caption"]
        item.filename = report["filename"]
        parts = validation["parts"]
        item.parts = gs1.CodeParts(**parts) if parts else None
        messages.append(tuple(validation["messages"]))
        if report["duplicate"]:
            duplicates.add(index)
    return messages, duplicates


def preview(item, options):
    result = _call(initialize(), "preview", item=_item(item), options=_label(options))
    size = result["width"], result["height"]
    image = Image.frombytes("L", size, base64.b64decode(result["pixels"]))
    return image, result["payload"], result["aim"]


def pdf_layout(options):
    return PdfLayout(**_call(initialize(), "layout", options=_options(options)))


def export_labels(items, options, update, cancelled, begin_commit=lambda: True):
    last_update = 0.0
    cancellation_accepted = False
    callback_error = None

    def signal(event, processed):
        nonlocal last_update, cancellation_accepted, callback_error
        try:
            if event == 0:
                now = monotonic()
                if now - last_update >= 0.1 or processed == len(items):
                    update(processed)
                    last_update = now
                return 0
            cancellation_accepted = cancelled() if event == 1 else not begin_commit()
        except Exception as error:
            callback_error = error
            cancellation_accepted = True
        return int(cancellation_accepted if event == 1 else not cancellation_accepted)

    try:
        result = _call(initialize(), "export", signal,
                       items=[_item(item) for item in items], options=_options(options))
    except ValueError:
        if callback_error is not None:
            raise callback_error
        if cancellation_accepted:
            raise ExportCancelled() from None
        raise
    return ExportResult(tuple(map(Path, result["files"])), result["succeeded"],
                        tuple((error["row"], error["reason"]) for error in result["errors"]))


def run_self_test(output_path):
    row, = read_code_list(gs1.DEFAULT_CODE)
    verify_items([row])
    label = LabelOptions(58, 30, 300, True)
    image, _, aim = preview(row, label)
    with TemporaryDirectory() as directory:
        folder = Path(directory)
        for kind in ("PDF", "PNG", "ZPL"):
            path = folder / "test.pdf" if kind == "PDF" else folder
            options = ExportOptions(kind, path, label, gs1.PDF_MODES[0], gs1.PDF_POSITIONS[0], 0, 0)
            result = export_labels([row], options, lambda _: None, lambda: False)
            if result.succeeded != 1 or result.errors or not result.files[0].stat().st_size:
                raise RuntimeError(f"Самопроверка экспорта {kind} завершилась ошибкой: {result.errors}")
    Path(output_path).write_text(
        f"OK\nCORE=Rust {gs1.APP_VERSION}\nAIM={aim}\nEXPORT=PDF,PNG,ZPL\nSIZE={image.width}x{image.height}\n",
        encoding="utf-8",
    )
