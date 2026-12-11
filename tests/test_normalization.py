"""Регрессии форматов GS1: python -m unittest discover -s tests -v."""
import base64
import unittest
from unittest.mock import patch

import gs1_core as app

ENCODED = (
    'MDEwNDY3MDU3NzUwMjcwMDIxNVZpOXFDM1lIZ3QqWXJWUHJ3WnIdOTFFRTEyHTky'
    'SXNPc0Z1NDY1SnZPWHFDT3BMOTZTZkc1RGgrZEpqN21RV2Nnb2dDTnY5ND0='
)
RAW = '0104670577502700215Vi9qC3YHgt*YrVPrwZr\x1d91EE12\x1d92IsOsFu465JvOXqCOpL96SfG5Dh+dJj7mQWcgogCNv94='
NORMALIZED = '[01]04670577502700[21]5Vi9qC3YHgt*YrVPrwZr[91]EE12[92]IsOsFu465JvOXqCOpL96SfG5Dh+dJj7mQWcgogCNv94='


def b64(value):
    if isinstance(value, str):
        value = value.encode('ascii')
    return base64.b64encode(value).decode('ascii')


class NormalizationTests(unittest.TestCase):
    def assertAccepted(self, source, expected=RAW):
        code = app.normalize_code(source)
        ok, messages, _ = app.validate_code(code)
        self.assertTrue(ok, messages)
        self.assertEqual(app.build_expected_payload(code), expected)
        self.assertEqual(app.normalize_code(code), code)
        return code

    def assertRejected(self, source):
        code = app.normalize_code(source)
        ok, messages, _ = app.validate_code(code)
        self.assertFalse(ok, (source, code, messages))

    def test_base64_exact(self):
        self.assertEqual(base64.b64decode(ENCODED), RAW.encode('ascii'))
        self.assertEqual(self.assertAccepted(ENCODED), NORMALIZED)
        self.assertEqual(len(RAW.encode('ascii')), 92)
        self.assertEqual(len(ENCODED), 124)
        self.assertEqual(RAW.count(app.GS), 2)
        self.assertEqual([i for i, c in enumerate(RAW) if c == app.GS], [38, 45])

    def test_wrapped_base64(self):
        self.assertAccepted('  ' + ENCODED[:64] + '\r\n' + ENCODED[64:] + '\n')

    def test_existing_formats(self):
        for source in (RAW, RAW+'\r\n', NORMALIZED,
                       RAW.replace(app.GS, ' '), RAW.replace(app.GS, ''),
                       '{FNC1}'+RAW.replace(app.GS, '{GS}'),
                       '<FNC1>'+RAW.replace(app.GS, '<GS>'),
                       ']d2'+RAW, 'è'+RAW,
                       NORMALIZED.replace('[', '(').replace(']', ')')):
            with self.subTest(source=source):
                self.assertEqual(self.assertAccepted(source), NORMALIZED)

    def test_default_code(self):
        expected = app.build_expected_payload(app.DEFAULT_CODE)
        self.assertAccepted(app.DEFAULT_CODE, expected)
        self.assertAccepted(b64(expected), expected)

    def test_serial_with_ai_like_text(self):
        # GS must take precedence over compact heuristics.
        for serial in ('A91ABCD92X', 'A(01)B', ' A+B/*=Z'):
            raw = RAW.replace('5Vi9qC3YHgt*YrVPrwZr', serial)
            with self.subTest(serial=serial):
                self.assertAccepted(raw, raw)
                self.assertAccepted(b64(raw), raw)

    def test_bad_field_values(self):
        for raw in (RAW.replace('04670577502700', '04670577502701'),
                    RAW.replace('5Vi9qC3YHgt*YrVPrwZr', ''),
                    RAW.replace('5Vi9qC3YHgt*YrVPrwZr', 'X'*21),
                    RAW.replace('EE12', 'EE1'),
                    RAW.replace('EE12', 'EE123'),
                    RAW.replace('IsOsFu', '!sOsFu'),
                    RAW[:RAW.index('92IsOsFu')+2]):
            with self.subTest(raw=raw):
                self.assertRejected(b64(raw))

    def test_bad_full_base64(self):
        for source in ('SGVsbG8=', ENCODED[:-1], ENCODED+'=',
                       ENCODED[:10]+'!'+ENCODED[11:], b64(ENCODED),
                       b64(b'\xff'+RAW.encode('ascii')),
                       b64(RAW.replace(app.GS, '')), b64(RAW.replace(app.GS, '', 1)),
                       b64(RAW.replace(app.GS, app.GS*2, 1)),
                       b64(NORMALIZED), b64(RAW+'\r'),
                       b64(RAW.replace('EE12', 'E\t12'))):
            with self.subTest(source=source):
                self.assertRejected(source)
                self.assertRejected(app.normalize_code(source))

    def test_pasted_list_codes_and_captions(self):
        items = app.read_code_list(f"{RAW}\r\n{ENCODED}\tСвоя подпись\n\nSGVsbG8=")
        self.assertEqual([item.row_no for item in items], [1, 2, 4])
        self.assertEqual([item.caption for item in items], ["", "Своя подпись", ""])
        for item in items[:2]:
            self.assertEqual(item.source_code, NORMALIZED)
            self.assertAccepted(item.source_code)
        self.assertRejected(items[2].source_code)

    def test_pasted_wrapped_base64_before_another_code(self):
        wrapped = "\r\n".join(ENCODED[i:i + 32] for i in range(0, len(ENCODED), 32))
        items = app.read_code_list(f"{wrapped}\tПодпись\n{ENCODED}\n{RAW}")
        self.assertEqual([item.row_no for item in items], [1, 5, 6])
        self.assertEqual(items[0].caption, "Подпись")
        for item in items:
            self.assertAccepted(item.source_code)


class LabelSizeTests(unittest.TestCase):
    def test_oversized_label_is_rejected_before_pillow_allocation(self):
        with patch.object(app.Image, "new", side_effect=AssertionError("Image allocated")):
            with self.assertRaisesRegex(ValueError, "Этикетка слишком велика"):
                app.compose_label(None, 10000, 10000, 600, "", False)

    def test_typical_and_a4_sizes(self):
        self.assertEqual(app.label_pixel_size(58, 30, 300), (685, 354))
        self.assertEqual(app.label_pixel_size(210, 297, 600), (4961, 7016))


class BarcodeTests(unittest.TestCase):
    @unittest.skipUnless(app.find_zint_library(), 'Native Zint library is unavailable')
    def test_symbol_roundtrip(self):
        code = app.normalize_code(ENCODED)
        symbol = app.generate_symbol(code, scale=4)
        decoded = app.decode_and_verify(symbol, RAW)
        self.assertEqual(decoded.symbology_identifier, ']d2')
        self.assertEqual(bytes(decoded.bytes), RAW.encode('ascii'))

    def test_caption_follows_the_symbol_in_the_rendered_label(self):
        code = app.normalize_code(app.DEFAULT_CODE)
        expected = app.build_expected_payload(code)
        symbol = app.generate_symbol(code)
        label = app.compose_label(symbol, 58, 40, 300, "EXAMPLE", True)
        decoded = app.decode_and_verify(label, expected)
        bottom = max(decoded.position.bottom_left.y, decoded.position.bottom_right.y)
        below = label.convert("L").crop((0, bottom, label.width, label.height))
        caption_bbox = below.point(lambda pixel: 255 if pixel < 128 else 0).getbbox()
        self.assertIsNotNone(caption_bbox)
        self.assertGreaterEqual(caption_bbox[1], 8)
        self.assertLessEqual(caption_bbox[1], 28)

    def test_payload_bytes_with_literal_punctuation(self):
        for serial in ('A[1]B(01)C', 'A91ABCD92X', ' A+B/*=Z', 'A^B|"C', 'AZ09'):
            raw = RAW.replace('5Vi9qC3YHgt*YrVPrwZr', serial)
            for source in (raw, b64(raw)):
                with self.subTest(serial=serial, encoded=source != raw):
                    code = app.normalize_code(source)
                    self.assertTrue(app.validate_code(code)[0])
                    image = app.generate_symbol(code)
                    decoded = app.decode_and_verify(image, raw)
                    self.assertEqual(bytes(decoded.bytes), raw.encode("ascii"))



if __name__ == '__main__':
    unittest.main()
