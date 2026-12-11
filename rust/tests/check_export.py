"""Read actual exported labels with the reference ZXing binding."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile

from compare_reference import RAW, reference
from PIL import Image


def check(image):
    expected = reference.build_expected_payload(reference.normalize_code(RAW))
    barcode = reference.decode_and_verify(image, expected)
    assert barcode.symbology_identifier == "]d2"
    assert barcode.bytes == expected.encode("ascii")


def main():
    parser = argparse.ArgumentParser()
    for name in ("binary", "encoder", "reader", "font"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--wine-paths", action="store_true")
    args = parser.parse_args()

    def path(value):
        value = value.resolve()
        return "Z:" + str(value).replace("/", "\\") if args.wine_paths else str(value)

    def run(destination, fmt, dpi, *, count=2, mode="label", cancel=False):
        request = {
            "input": "\n".join([RAW] + [RAW + "\tПартия A"] * (count - 1) + ["invalid"]),
            "encoder": path(args.encoder),
            "reader": path(args.reader),
            "font": path(args.font),
            "options": {
                "format": fmt, "path": path(destination),
                "label": {"width_mm": 58, "height_mm": 40, "dpi": dpi, "show_caption": True},
                "pdf_mode": mode, "position": "center", "margin_mm": 4, "gap_mm": 2,
            },
            "cancel": cancel,
        }
        result = subprocess.run(
            [str(args.binary.resolve()), "--export"], input=json.dumps(request).encode(),
            capture_output=True, timeout=90,
        )
        if cancel:
            assert result.returncode != 0 and "отменён" in result.stderr.decode(), result.stderr
            return
        assert result.returncode == 0, result.stderr
        report = json.loads(result.stdout)
        assert report["succeeded"] == count and len(report["errors"]) == 1, report
        return report

    def pdf_images(source, destination, dpi):
        subprocess.run(
            ["gs", "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pnggray",
             f"-r{dpi}", f"-sOutputFile={destination}/page-%02d.png", str(source)],
            check=True, timeout=90,
        )
        return sorted(destination.glob("page-*.png"))

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for dpi in ((203,) if args.wine_paths else (203, 300, 600)):
            for fmt in ("png", "pdf", "zpl"):
                destination = root / f"{fmt}-{dpi}"
                destination.mkdir()
                target = destination / "labels.pdf" if fmt == "pdf" else destination
                run(target, fmt, dpi)
                width = round(58 * dpi / 25.4)
                height = round(40 * dpi / 25.4)
                files = sorted(destination.glob(f"*.{fmt}"))
                if fmt == "pdf":
                    files = pdf_images(target, destination, dpi)
                assert len(files) == 2
                for file in files:
                    if fmt == "zpl":
                        match = re.search(
                            r"\^PW(\d+)\n\^LL(\d+)\n\^FO0,0\n\^GFA,(\d+),(\d+),(\d+),([A-F0-9]+)",
                            file.read_text(),
                        )
                        w, h, size, total, stride = map(int, match.groups()[:5])
                        packed = bytes.fromhex(match[6])
                        assert (w, h, size, total, len(packed)) == (width, height, stride*h, stride*h, stride*h)
                        check(Image.frombytes("1", (w, h), packed, "raw", "1;I", stride, 1))
                    else:
                        with Image.open(file) as image:
                            assert abs(image.width - width) <= 1 and abs(image.height - height) <= 1
                            if fmt == "png":
                                assert all(abs(measured - dpi) < 0.02 for measured in image.info["dpi"])
                            check(image)
                if fmt != "pdf":
                    before = {file.name: file.read_bytes() for file in files}
                    run(target, fmt, dpi, cancel=True)
                    assert {file.name: file.read_bytes() for file in destination.iterdir()} == before
                    run(target, fmt, dpi)
                    assert len(list(destination.iterdir())) == 4
                    assert all((destination / name).read_bytes() == data for name, data in before.items())
        if not args.wine_paths:
            options = root / "a4"
            options.mkdir()
            target = options / "grid.pdf"
            run(target, "pdf", 203, count=19, mode="grid_a4")
            pages = pdf_images(target, options, 203)
            assert len(pages) == 2
            for path_name, expected_count in zip(pages, (18, 1)):
                with Image.open(path_name) as image:
                    assert abs(image.width - 210 * 203 / 25.4) < 1
                    assert abs(image.height - 297 * 203 / 25.4) < 1
                    scale = 203 / 25.4
                    left = (210 - (3 * 58 + 2 * 2)) / 2
                    top = (297 - (6 * 40 + 5 * 2)) / 2
                    for slot in range(18):
                        x = left + (slot % 3) * 60
                        y = top + (slot // 3) * 42
                        rectangle = tuple(round(v * scale) for v in (x, y, x + 58, y + 40))
                        crop = image.crop(rectangle)
                        if slot < expected_count:
                            check(crop)
                        else:
                            assert crop.getextrema() == (255, 255)
    print("PNG, PDF and ZPL export, GS1 readback, collisions and cancellation passed.")


if __name__ == "__main__":
    main()
