import unittest

from fastapi import HTTPException

from app.csv_upload import MAX_CSV_ROWS, parse_csv


class CsvParsingTests(unittest.TestCase):
    def test_reordered_header_bom_and_multiline_are_preserved(self):
        data = '\ufeffraw_text,external_id,source\r\n"first\r\nsecond","",email\r\nother,external-1,dm'.encode()
        rows, warning = parse_csv(data)
        self.assertIsNone(warning)
        self.assertEqual([row.row_number for row in rows], [2, 4])
        self.assertEqual(rows[0].submission.raw_text, "first\r\nsecond")
        self.assertIsNone(rows[0].submission.external_id)
        self.assertEqual(rows[1].submission.external_id, "external-1")

    def test_valid_rows_survive_bad_field_count_and_unrecoverable_quoting(self):
        data = b'source,raw_text\nemail,parsed first\nextra\ndm,parsed afterward\nform,"open\nemail,ambiguous\n'
        rows, warning = parse_csv(data)
        self.assertEqual([row.row_number for row in rows], [2, 3, 4, 5])
        self.assertEqual(rows[1].error, "Expected 2 fields, got 1.")
        self.assertEqual(rows[2].submission.raw_text, "parsed afterward")
        self.assertEqual(rows[3].error, "Malformed CSV quoting.")
        self.assertIn("line 5", warning)

    def test_junk_after_single_closed_quoted_field_preserves_next_row(self):
        rows, warning = parse_csv(b'source,raw_text\nemail,"closed"junk\ndm,still readable\n')
        self.assertIsNone(warning)
        self.assertEqual(rows[0].error, "Malformed CSV quoting.")
        self.assertEqual(rows[1].submission.raw_text, "still readable")

    def test_headers_empty_files_and_limits(self):
        cases = [
            (b"", 400),
            (b"source,raw_text\n", 400),
            (b"source,text\nemail,raw\n", 400),
            (b"source,source,raw_text\n", 400),
            (b"source,raw_text,another\n", 400),
            (b"source,raw_text\nemail,\xff\n", 400),
            (b"source,raw_text\n" + b"email,raw\n" * (MAX_CSV_ROWS + 1), 413),
        ]
        for data, status in cases:
            with self.subTest(data_size=len(data)):
                with self.assertRaises(HTTPException) as error:
                    parse_csv(data)
                self.assertEqual(error.exception.status_code, status)
        rows, _ = parse_csv(b"source,raw_text\n" + b"email,raw\n" * MAX_CSV_ROWS)
        self.assertEqual(len(rows), MAX_CSV_ROWS)
