"""Exercise the Rust core against the Python 5.2.0 reference and independent ZXing."""
import argparse
import base64
import io
import json
import random
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import gs1_core as reference
from test_normalization import ENCODED, NORMALIZED, RAW
from label_export import verify_items


def encoded(raw):
    return base64.b64encode(raw.encode("ascii")).decode("ascii")


def fixtures():
    gs = reference.GS
    formats = [
        RAW, RAW + "\r\n", NORMALIZED, RAW.replace(gs, " "), RAW.replace(gs, ""),
        "{FNC1}" + RAW.replace(gs, "{GS}"), "<FNC1>" + RAW.replace(gs, "<GS>"),
        "]d2" + RAW, "è" + RAW, NORMALIZED.replace("[", "(").replace("]", ")"),
        ENCODED, ENCODED[:64] + "\r\n" + ENCODED[64:],
    ]
    raster = [(value, RAW) for value in formats]
    for n in range(32, 127):
        for payload in (RAW.replace("5Vi9qC3YHgt*YrVPrwZr", f"A{chr(n)}B"),
                        RAW.replace("EE12", f"A{chr(n)}B1")):
            raster.extend([(payload, payload), (encoded(payload), payload)])
    invalid = [
        "", "wrong", "SGVsbG8=", ENCODED[:-1], ENCODED + "=", encoded(ENCODED),
        encoded(RAW.replace(gs, "")), encoded(RAW.replace(gs, "", 1)),
        NORMALIZED.replace("04670577502700", "04670577502701"),
        NORMALIZED.replace("04670577502700", "٠٤٦٧٠٥٧٧٥٠٢٧٠٠"),
        NORMALIZED.replace("04670577502700", "\U00011f50" * 14),
        NORMALIZED.replace("EE12", "ЕE12"),
        NORMALIZED.replace("5Vi9qC3YHgt*YrVPrwZr", "Я"),
        NORMALIZED.replace("5Vi9qC3YHgt*YrVPrwZr", "X" * 21),
    ]
    rng = random.Random(520)
    payload_prefix = NORMALIZED.split("[92]")[0] + "[92]"
    encoded_chars = "AbZ9+/-_="
    tails = [payload_prefix + "".join(rng.choices(encoded_chars, k=rng.randrange(36))) for _ in range(2000)]
    batches = [
        "", f"{RAW}\n{ENCODED}\tПодпись\r\nwrong",
        f"{ENCODED[:64]}\n{ENCODED[64:]}\tПартия\n{RAW}",
        f"\n\tТолько подпись\r{RAW}\tПробелы  \n",
        "\n".join(RAW.replace("5Vi9qC3YHgt*YrVPrwZr", serial)
                  for serial in ("DUP", "DUP", "dup_2", "DUP", "dup", "D/UP", "D:UP")),
    ]
    requests = [{"input": value} for value, _ in raster]
    requests.extend({"input": value, "strict_gtin": strict}
                    for value in invalid + tails for strict in (True, False))
    requests.extend({"input": value, "batch": True, "verify": verify}
                    for value in batches for verify in (False, True))
    return requests, raster


def expected(request):
    if request.get("batch"):
        items = reference.read_code_list(request["input"])
        if request.get("verify"):
            messages, duplicates = verify_items(items)
            return [
                {"row_no": item.row_no, "caption": item.caption, "filename": item.filename,
                 "duplicate": i in duplicates,
                 "validation": {"ok": item.status == "Готов", "messages": list(messages[i]),
                                "parts": asdict(item.parts) if item.parts else None}}
                for i, item in enumerate(items)
            ]
        return [{key: getattr(item, key) for key in ("row_no", "source_code", "caption")}
                for item in items]
    normalized = reference.normalize_code(request["input"])
    ok, messages, parts = reference.validate_code(normalized, request.get("strict_gtin", True))
    return {
        "normalized": normalized,
        "validation": {"ok": ok, "messages": messages, "parts": asdict(parts) if parts else None},
        "payload": reference.build_expected_payload(normalized) if parts else None,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", nargs="?", type=Path)
    parser.add_argument("--record", type=Path, help="Record outcomes using the release's Python 3.11")
    parser.add_argument("--baseline", type=Path, help="Use recorded Python 3.11 outcomes")
    parser.add_argument("--zint", type=Path)
    args = parser.parse_args()
    requests, raster = fixtures()
    if args.record:
        if sys.version_info[:2] != (3, 11):
            parser.error("Recording the Windows release baseline requires Python 3.11.")
        args.record.write_text(json.dumps([expected(request) for request in requests]), encoding="utf-8")
        return
    if args.binary is None:
        parser.error("Supply the Rust binary.")
    if args.baseline is None and sys.version_info[:2] != (3, 11):
        parser.error("Use Python 3.11 or a --baseline recorded with it.")
    executable = str(args.binary.resolve())
    reference_results = (json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline
                         else [expected(request) for request in requests])
    result = subprocess.run(
        [executable], input="\n".join(map(json.dumps, requests)).encode(),
        capture_output=True, check=True,
    )
    lines = result.stdout.splitlines()
    assert len(lines) == len(requests) == len(reference_results)
    for index, (request, line, reference_result) in enumerate(zip(requests, lines, reference_results), 1):
        assert json.loads(line) == reference_result, (index, request, json.loads(line), reference_result)
    print(f"{len(requests)} parser and batch results match the Python reference.")

    if args.zint:
        from PIL import Image

        for source, payload in raster:
            pgm = subprocess.check_output([executable, str(args.zint.resolve())], input=source.encode())
            with Image.open(io.BytesIO(pgm)) as image:
                original = reference.generate_symbol(reference.normalize_code(source))
                assert image.size == original.size and image.tobytes() == original.tobytes()
                decoded = reference.decode_and_verify(image, payload)
                assert decoded.symbology_identifier == "]d2"
                assert decoded.bytes == payload.encode("ascii")
        print(f"{len(raster)} Rust-generated symbols match the raster and decode byte for byte.")


if __name__ == "__main__":
    main()
