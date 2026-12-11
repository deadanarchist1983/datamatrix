import base64
import binascii
import math
import os
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageOps


APP_TITLE = "PROJECTZ GS1 DataMatrix — Честный Знак"
APP_VERSION = "6.0.2"
GS = "\x1d"

# ВАЖНО: структура зафиксирована и не должна изменяться:
# {FNC1}01GTIN21SERIAL{GS}91KEY{GS}92CRYPTO
DEFAULT_CODE = (
    "[01]04602322013476"
    "[21]5n2wdl(iVFd8("
    "[91]EE11"
    "[92]TnOUjY60KSfpW290LByTGoAtveyffIm2zEmPZlbBrqY="
)

ALLOWED_SERIAL_RE = re.compile(r'^[\x20-\x7E]+$')
SAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1F]')

LABEL_PRESETS = {
    "100 × 73 мм": (100.0, 73.0),
    "58 × 30 мм": (58.0, 30.0),
    "58 × 40 мм": (58.0, 40.0),
    "43 × 25 мм": (43.0, 25.0),
    "30 × 20 мм": (30.0, 20.0),
    "Пользовательский": None,
}


PDF_MODES = (
    "Одна этикетка — страница по размеру",
    "Одна этикетка на A4",
    "Сетка на A4",
)
PDF_POSITIONS = ("По центру", "Сверху слева", "Сверху справа")
LABEL_DPI = (203, 300, 600)
SETTINGS_DEFAULTS = {
    "preset": "58 × 30 мм",
    "width": 58.0,
    "height": 30.0,
    "dpi": 300,
    "show_caption": True,
    "pdf_mode": PDF_MODES[0],
    "pdf_position": PDF_POSITIONS[0],
    "pdf_margin": 12.0,
    "pdf_gap": 5.0,
}


@dataclass
class CodeParts:
    gtin: str
    serial: str
    key91: str
    crypto92: str


@dataclass
class BatchItem:
    row_no: int
    source_code: str
    caption: str = ""
    filename: str = ""
    status: str = ""
    parts: Optional[CodeParts] = None


def find_zint_library() -> Optional[Path]:
    override = os.environ.get("PROJECTZ_ZINT_LIBRARY")
    if override:
        path = Path(override)
    else:
        root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        name = "projectz_zint.dll" if os.name == "nt" else "libprojectz_zint.so"
        path = root / "native" / name
    return path.resolve() if path.is_file() else None


@lru_cache(maxsize=1)
def _zint_encoder():
    import ctypes

    path = find_zint_library()
    if path is None:
        raise RuntimeError("Библиотека Zint отсутствует. Проверьте комплект сборки.")
    library = ctypes.CDLL(str(path))
    encoder = library.gs1_encode
    encoder.argtypes = [
        ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_int,
        ctypes.POINTER(ctypes.c_char), ctypes.c_int,
    ]
    encoder.restype = ctypes.c_int
    return encoder


def _normalize_raw_gs(value: str) -> Optional[str]:
    """Разобрать точные ASCII GS без замены символов внутри полей."""
    match = re.fullmatch(
        r"01([0-9]{14})21([\x20-\x7e]*)\x1d91([\x20-\x7e]{4})\x1d92([\x20-\x7e]+)",
        value,
    )
    if not match:
        return None
    gtin, serial, key91, crypto92 = match.groups()
    normalized = f"[01]{gtin}[21]{serial}[91]{key91}[92]{crypto92}"
    # Защититься от неоднозначной интерпретации буквальных AI-маркеров
    # внутри полей: не принимать результат с изменившейся нагрузкой.
    try:
        if build_expected_payload(normalized) == value:
            return normalized
    except ValueError:
        pass
    return None


def normalize_code(text: str) -> str:
    """Нормализовать обычный ввод или полный GS1-код в стандартном Base64."""
    # str.splitlines() считает ASCII 29 (GS) разделителем строк!
    # Удаляем только переносы CR/LF, сохраняя реальные разделители GS.
    value = text.replace("\r", "").replace("\n", "").strip(" \t")
    direct = _normalize_direct(value)
    try:
        parse_code(direct)
        return direct
    except ValueError:
        pass

    # Декодируем только целую строку и только один раз. Не декодируем AI 92.
    # При неверном Base64 или отсутствии двух GS оставляем исходный ввод:
    # обычный валидатор сообщит об ошибке, в том числе в пакетном режиме.
    if not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", value):
        return direct
    try:
        decoded = base64.b64decode(value, validate=True)
        # Требуем каноническое стандартное Base64, включая нужный padding.
        if base64.b64encode(decoded).decode("ascii") != value:
            return direct
        raw = decoded.decode("ascii")
    except (binascii.Error, UnicodeError, ValueError):
        return direct
    normalized = _normalize_raw_gs(raw)
    return normalized if normalized is not None else direct


def _normalize_direct(value: str) -> str:
    """
    Принимает несколько представлений одного и того же кода:

    1. [01]GTIN[21]SERIAL[91]KEY[92]CRYPTO
    2. {FNC1}01GTIN21SERIAL{GS}91KEY{GS}92CRYPTO
    3. <FNC1>01GTIN21SERIAL<GS>91KEY<GS>92CRYPTO
    4. Строку с настоящим ASCII GS (код 29)
    5. Вариант со скобками: (01)...(21)...(91)...(92)...
    6. Сырую строку сканера с пробелами перед AI 91 и AI 92:
       01...21СЕРИЙНЫЙ 91КЛЮЧ 92КРИПТОХВОСТ

    Внутреннее представление всегда возвращается в квадратных скобках.
    """
    # Убираем AIM-префикс сканера, если он был скопирован вместе с данными.
    if value.startswith("]d2"):
        value = value[3:]

    # Some scanner exports display the leading FNC1 as a single non-ASCII
    # character (for example U+00E8, ``è``). Accept that representation only
    # when it is immediately followed by a complete GS1 AI 01 + GTIN + AI 21.
    # Do not strip arbitrary ASCII characters: a damaged code must remain an
    # error instead of being silently altered.
    if re.match(r"^[^\x00-\x7f]01[0-9]{14}21", value):
        value = value[1:]

    # Сначала разбираем точную сырую нагрузку. Например, в серийном
    # номере могут встречаться скобки или последовательности 91...92.
    exact = _normalize_raw_gs(value)
    if exact is not None:
        return exact

    # Уже нормализованный пользовательский формат.
    if re.fullmatch(
        r"\[01\]\d{14}\[21\].*?\[91\].{4}\[92\].+",
        value,
        re.DOTALL,
    ):
        return value

    # Нормализуем обозначения AI со скобками.
    for ai in ("01", "21", "91", "92"):
        value = value.replace(f"({ai})", f"[{ai}]")

    # Уже нормализованный пользовательский формат.
    if re.fullmatch(
        r"\[01\]\d{14}\[21\].*?\[91\].{4}\[92\].+",
        value,
        re.DOTALL,
    ):
        return value

    # Видимое представление служебных символов.
    value = re.sub(r"^(?:\{FNC1\}|<FNC1>)", "", value, flags=re.IGNORECASE)

    gs_marker = r"(?:\{GS\}|<GS>|\x1d)"
    match = re.fullmatch(
        rf"01(\d{{14}})"
        rf"21(.*?)"
        rf"{gs_marker}91(.{{4}})"
        rf"{gs_marker}92(.+)",
        value,
        re.DOTALL | re.IGNORECASE,
    )
    if match:
        gtin, serial, key91, crypto92 = match.groups()
        return (
            f"[01]{gtin}"
            f"[21]{serial}"
            f"[91]{key91}"
            f"[92]{crypto92}"
        )

    # Сырая строка сканера, где пробелы отделяют AI 91 и AI 92.
    # Пример:
    # 0104603721560172215GOE8bBs%?Exu 91EE12 92XxR7...
    raw_space_match = re.fullmatch(
        r"01(\d{14})"
        r"21(.+?)"
        r"\s+91(.{4})"
        r"\s+92(.+)",
        value,
        re.DOTALL,
    )
    if raw_space_match:
        gtin, serial, key91, crypto92 = raw_space_match.groups()
        return (
            f"[01]{gtin}"
            f"[21]{serial.rstrip()}"
            f"[91]{key91}"
            f"[92]{crypto92.strip()}"
        )

    # Некоторые сканеры удаляют разделители полностью:
    # 01GTIN21SERIAL91KEY92CRYPTO. AI 91 и AI 92 имеют фиксированную
    # структуру, поэтому такой текст можно восстановить. Это совместимость
    # с выводом сканера; при генерации программа всё равно добавляет GS.
    compact_match = re.fullmatch(
        r"01(\d{14})21(.+?)91(.{4})92(.+)",
        value,
        re.DOTALL,
    )
    if compact_match and GS not in value:
        gtin, serial, key91, crypto92 = compact_match.groups()
        return (
            f"[01]{gtin}"
            f"[21]{serial}"
            f"[91]{key91}"
            f"[92]{crypto92}"
        )

    # Поддержка строки без видимых GS, но с явными AI в квадратных скобках.
    bracketed = value
    bracketed = bracketed.replace("{GS}", "").replace("<GS>", "").replace(GS, "")
    if re.fullmatch(
        r"\[01\]\d{14}\[21\].*?\[91\].{4}\[92\].+",
        bracketed,
        re.DOTALL | re.IGNORECASE,
    ):
        return bracketed

    return value


def parse_code(code: str) -> CodeParts:
    match = re.fullmatch(
        r"\[01\](\d{14})"
        r"\[21\](.*?)"
        r"\[91\](.{4})"
        r"\[92\](.+)",
        code,
        re.DOTALL,
    )
    if not match:
        raise ValueError(
            "Ожидаемый формат: "
            "[01]14 цифр GTIN[21]серийный номер[91]4 символа[92]криптохвост "
            "или полный код в Base64 с двумя ASCII GS (29)."
        )
    return CodeParts(*match.groups())


def gtin_check_digit(gtin_without_check: str) -> int:
    total = 0
    for index, char in enumerate(reversed(gtin_without_check)):
        total += int(char) * (3 if index % 2 == 0 else 1)
    return (10 - total % 10) % 10


def validate_gtin(gtin: str) -> Tuple[bool, str]:
    if len(gtin) != 14 or not gtin.isdigit():
        return False, "GTIN должен содержать 14 цифр."
    expected = gtin_check_digit(gtin[:-1])
    actual = int(gtin[-1])
    if expected != actual:
        return False, (
            f"Неверная контрольная цифра GTIN: указана {actual}, "
            f"ожидается {expected}."
        )
    return True, "GTIN корректен."


def validate_base64_loose(value: str) -> Tuple[bool, str]:
    if not value:
        return False, "Поле AI 92 не может быть пустым."
    if not re.fullmatch(r"[A-Za-z0-9+/=_-]+", value):
        return False, "AI 92 содержит символы вне Base64/Base64URL."
    try:
        padded = value + "=" * ((4 - len(value) % 4) % 4)
        base64.b64decode(padded.replace("-", "+").replace("_", "/"), validate=False)
    except Exception:
        return False, "AI 92 не удалось интерпретировать как Base64."
    return True, "AI 92 выглядит корректно."


def validate_code(code: str, strict_gtin: bool = True) -> Tuple[bool, List[str], Optional[CodeParts]]:
    messages: List[str] = []
    try:
        parts = parse_code(code)
    except ValueError as exc:
        return False, [str(exc)], None

    if not parts.serial:
        messages.append("AI 21 не может быть пустым.")
    elif len(parts.serial) > 20:
        messages.append(f"AI 21 длиннее 20 символов: {len(parts.serial)}.")
    elif not ALLOWED_SERIAL_RE.fullmatch(parts.serial):
        messages.append("AI 21 содержит управляющие или не-ASCII символы.")

    if len(parts.key91) != 4:
        messages.append("AI 91 должен содержать ровно 4 символа.")
    elif not ALLOWED_SERIAL_RE.fullmatch(parts.key91):
        messages.append("AI 91 содержит недопустимые символы.")

    ok92, msg92 = validate_base64_loose(parts.crypto92)
    if not ok92:
        messages.append(msg92)

    gtin_ok, gtin_msg = validate_gtin(parts.gtin)
    if strict_gtin and not gtin_ok:
        messages.append(gtin_msg)

    if any(ord(ch) < 32 or ord(ch) > 126 for ch in parts.serial + parts.key91 + parts.crypto92):
        messages.append("В переменных полях есть управляющие или не-ASCII символы.")

    return not messages, messages or ["Структура и поля корректны."], parts


def build_expected_payload(code: str) -> str:
    parts = parse_code(code)
    return (
        f"01{parts.gtin}"
        f"21{parts.serial}{GS}"
        f"91{parts.key91}{GS}"
        f"92{parts.crypto92}"
    )


def visible_payload(payload: str) -> str:
    return "{FNC1}" + payload.replace(GS, "{GS}")


def generate_symbol(code: str, scale: int = 4) -> Image.Image:
    import ctypes

    raw = build_expected_payload(code).encode("ascii")
    maximum_side = 144
    pixels = (ctypes.c_ubyte * (maximum_side ** 2))()
    error = ctypes.create_string_buffer(200)
    side = _zint_encoder()(raw, len(raw), pixels, len(pixels), error, len(error))
    if not 1 <= side <= maximum_side:
        details = error.value.decode("ascii", errors="replace")
        raise RuntimeError(f"Не удалось создать GS1 DataMatrix. {details}")
    image = Image.frombytes("L", (side, side), bytes(pixels[:side * side]))
    cell = max(2, scale)
    image = image.resize((side * cell, side * cell), Image.Resampling.NEAREST)
    image = ImageOps.expand(image, border=max(4, cell * 2), fill=255)
    image.info["module_px"] = cell
    return image


def decode_and_verify(symbol: Image.Image, expected_payload: str):
    import zxingcpp

    image = symbol if symbol.mode == "L" else symbol.convert("L")
    decode_options = {
        "formats": zxingcpp.BarcodeFormat.DataMatrix,
        "text_mode": zxingcpp.TextMode.Plain,
        "try_rotate": True,
        "try_downscale": True,
    }
    try:
        decoded = zxingcpp.read_barcode(image, try_invert=True, **decode_options)
    except TypeError:
        # zxing-cpp 2.2 is the last practical Python 3.8/Windows 7 wheel and
        # predates the try_invert keyword used by the current release.
        decoded = zxingcpp.read_barcode(image, **decode_options)
    if decoded is None or not decoded.valid:
        raise RuntimeError("Контрольное считывание DataMatrix не выполнено.")

    raw = getattr(decoded, "bytes", None)
    actual = (
        bytes(raw).decode("latin-1")
        if isinstance(raw, (bytes, bytearray))
        else decoded.text
    )

    if decoded.symbology_identifier != "]d2":
        raise RuntimeError(
            "Символ прочитан не как GS1 DataMatrix. "
            f"AIM: {decoded.symbology_identifier}"
        )
    if actual != expected_payload:
        raise RuntimeError(
            "Считанные данные не совпали.\n"
            f"Ожидалось: {visible_payload(expected_payload)}\n"
            f"Прочитано: {visible_payload(actual)}"
        )
    return decoded


def load_font(size: int, bold: bool = False):
    names = (
        r"C:\Windows\Fonts\arialbd.ttf" if bold else r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\calibrib.ttf" if bold else r"C:\Windows\Fonts\calibri.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf" if bold else r"C:\Windows\Fonts\segoeui.ttf",
    )
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default()


def label_pixel_size(width_mm: float, height_mm: float, dpi: int) -> tuple[int, int]:
    if not all(math.isfinite(value) and value > 0 for value in (width_mm, height_mm, dpi)):
        raise ValueError("Укажите положительный размер этикетки и DPI.")
    width_px = max(1, round(width_mm / 25.4 * dpi))
    height_px = max(1, round(height_mm / 25.4 * dpi))
    if max(width_px, height_px) > 12_000 or width_px * height_px > 40_000_000:
        raise ValueError("Этикетка слишком велика. Уменьшите размер или DPI.")
    return width_px, height_px


def compose_label(
    symbol: Image.Image,
    width_mm: float,
    height_mm: float,
    dpi: int,
    caption: str,
    show_caption: bool,
) -> Image.Image:
    """
    Размещает DataMatrix и подпись в отдельных областях.

    Код и подпись центрируются единым блоком с небольшим зазором.
    """
    width_px, height_px = label_pixel_size(width_mm, height_mm, dpi)
    label = Image.new("L", (width_px, height_px), 255)

    margin = max(6, round(1.5 / 25.4 * dpi))
    gap = max(2, round(0.6 / 25.4 * dpi))

    font = None
    text_bbox = (0, 0, 0, 0)
    caption_block_h = 0

    if show_caption and caption:
        # Подбираем размер шрифта, чтобы длинная подпись помещалась по ширине.
        font_size = max(10, round(2.5 / 25.4 * dpi))
        probe = ImageDraw.Draw(label)

        while font_size >= 8:
            font = load_font(font_size)
            text_bbox = probe.textbbox((0, 0), caption, font=font)
            text_w = text_bbox[2] - text_bbox[0]
            if text_w <= width_px - 2 * margin:
                break
            font_size -= 1

        text_h = text_bbox[3] - text_bbox[1]
        caption_block_h = text_h + gap

    available_w = width_px - 2 * margin
    available_h = height_px - 2 * margin - caption_block_h
    module_px = symbol.info.get("module_px", 1)
    columns, rows = symbol.width // module_px, symbol.height // module_px
    scale = min(available_w // columns, available_h // rows)
    if scale < 1:
        raise ValueError("Размер этикетки слишком мал для DataMatrix и подписи.")

    # Preserve the existing symbol size when it fits. For small labels, use
    # the next smaller whole-pixel module size rather than clip the border.
    scale = (scale // module_px) * module_px or scale
    rendered = symbol.resize((columns * scale, rows * scale), Image.Resampling.NEAREST)
    group_height = rendered.height + caption_block_h
    x = (width_px - rendered.width) // 2
    y = (height_px - group_height) // 2
    label.paste(rendered, (x, y))

    if font is not None:
        text_w = text_bbox[2] - text_bbox[0]
        text_x = (width_px - text_w) // 2 - text_bbox[0]
        text_y = y + rendered.height + gap - text_bbox[1]
        ImageDraw.Draw(label).text((text_x, text_y), caption, font=font, fill=0)

    return label.convert("RGB")


def image_to_zpl(label: Image.Image, width_mm: float, height_mm: float, dpi: int) -> str:
    mono = label if label.mode == "1" else label.convert("1")
    width, height = mono.size
    bytes_per_row = (width + 7) // 8
    black = ImageOps.invert(mono.convert("L")).convert("1")
    packed = black.tobytes()
    total_bytes = len(packed)
    data = packed.hex().upper()
    return (
        "^XA\n"
        "^PW{width}\n"
        "^LL{height}\n"
        "^FO0,0\n"
        f"^GFA,{total_bytes},{total_bytes},{bytes_per_row},{data}\n"
        "^FS\n"
        "^XZ\n"
    ).format(width=width, height=height)


def default_export_directory() -> Path:
    home = Path.home()
    if os.name == "nt":
        import ctypes
        from uuid import UUID

        # FOLDERID_Downloads also resolves a folder moved through Windows Properties.
        folder_id = (ctypes.c_ubyte * 16).from_buffer_copy(
            UUID("374DE290-123F-4565-9164-39C4925E467B").bytes_le
        )
        result = ctypes.c_wchar_p()
        resolve = ctypes.windll.shell32.SHGetKnownFolderPath
        resolve.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_wchar_p),
        ]
        resolve.restype = ctypes.c_long
        free = ctypes.windll.ole32.CoTaskMemFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = None
        try:
            if resolve(ctypes.byref(folder_id), 0, None, ctypes.byref(result)) == 0 and result.value:
                downloads = Path(result.value)
                if downloads.is_dir():
                    return downloads
        finally:
            free(result)

    downloads = home / "Downloads"
    return downloads if downloads.is_dir() else home


def safe_filename(value: str, fallback: str = "datamatrix") -> str:
    cleaned = SAFE_FILENAME_RE.sub("_", value).strip(" ._")
    return (cleaned or fallback)[:120]


def read_code_list(text: str) -> List[BatchItem]:
    """Прочитать строки из буфера, сохранив ASCII GS и подписи после табуляции."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    items = []
    index = 0
    while index < len(lines):
        row_no = index + 1
        source, _, caption = lines[index].partition("\t")
        index += 1
        source = source.strip(" ")
        if not source and not caption.strip():
            continue

        code = normalize_code(source)
        # Продолжения могут содержать только Base64. Новый полный код
        # (в том числе Base64) всегда начинает собственную запись.
        if source.startswith("MDE") and code == source and not caption:
            combined = source
            for next_index in range(index, len(lines)):
                fragment, separator, next_caption = lines[next_index].partition("\t")
                fragment = fragment.strip(" ")
                if not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", fragment):
                    break
                if normalize_code(fragment) != fragment:
                    break
                combined += fragment
                candidate = normalize_code(combined)
                if candidate != combined and validate_code(candidate, strict_gtin=False)[0]:
                    code = candidate
                    caption = next_caption
                    index = next_index + 1
                if separator or fragment.endswith("="):
                    break

        items.append(BatchItem(row_no=row_no, source_code=code, caption=caption.strip()))
    return items


def run_self_test(output_path: str) -> None:
    """Exercise the packaged encoder/decoder without opening the GUI."""
    code = normalize_code(DEFAULT_CODE)
    ok, messages, _ = validate_code(code, strict_gtin=False)
    if not ok:
        raise RuntimeError("; ".join(messages))
    symbol = generate_symbol(code, scale=2)
    decoded = decode_and_verify(symbol, build_expected_payload(code))
    Path(output_path).write_text(
        f"OK\nAIM={decoded.symbology_identifier}\nSIZE={symbol.width}x{symbol.height}\n",
        encoding="utf-8",
    )
