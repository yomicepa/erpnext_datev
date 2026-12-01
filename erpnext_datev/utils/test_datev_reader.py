import io
import zipfile
from datetime import date
from decimal import Decimal
from unittest import TestCase

from erpnext_datev.utils.datev_reader import (
	CATEGORY_ACCOUNT_NAMES,
	CATEGORY_TRANSACTIONS,
	DatevFormatError,
	get,
	parse_amount,
	parse_booking_date,
	read_file,
	read_upload,
)

HEADER = (
	'"EXTF";700;21;"Buchungsstapel";13;20260101120000000;;"RE";"";;1001;54321;'
	'{fy};4;{start};{end};"Test";;1;;0;"EUR";;;;;"04";;;;'
)
COLUMNS = '"Umsatz (ohne Soll/Haben-Kz)";"Soll/Haben-Kennzeichen";"Konto";"Gegenkonto (ohne BU-Schlüssel)";"BU-Schlüssel";"Belegdatum";"Belegfeld 1";"Buchungstext"'


def booking_file(rows, fy="20260101", start="20260101", end="20261231", sep=";", encoding="cp1252"):
	lines = [HEADER.format(fy=fy, start=start, end=end), COLUMNS, *rows]
	text = "\r\n".join(lines)
	if sep != ";":
		text = text.replace(";", sep)
	return text.encode(encoding)


class TestDatevReader(TestCase):
	def test_header(self):
		f = read_file("EXTF_Buchungsstapel.csv", booking_file([]))
		h = f.header
		self.assertEqual(h.format_type, "EXTF")
		self.assertEqual(h.category, CATEGORY_TRANSACTIONS)
		self.assertEqual(h.consultant_number, "1001")
		self.assertEqual(h.client_number, "54321")
		self.assertEqual(h.fiscal_year_start, date(2026, 1, 1))
		self.assertEqual(h.account_length, 4)
		self.assertEqual(h.date_from, date(2026, 1, 1))
		self.assertEqual(h.date_to, date(2026, 12, 31))
		self.assertEqual(h.currency, "EUR")
		self.assertEqual(h.skr, "04")

	def test_rows_by_column_name(self):
		f = read_file("x.csv", booking_file(['119,00;"S";"1800";"4400";"";"1503";"RE-1";"Bürobedarf äöü"']))
		self.assertEqual(len(f.rows), 1)
		line, row = f.rows[0]
		self.assertEqual(line, 3)
		self.assertEqual(get(row, "Umsatz (ohne Soll/Haben-Kz)"), "119,00")
		self.assertEqual(get(row, "Gegenkonto (ohne BU-Schlüssel)"), "4400")
		# cp1252 umlauts survive
		self.assertEqual(get(row, "Buchungstext"), "Bürobedarf äöü")

	def test_utf8_and_comma_separator(self):
		content = booking_file(
			['"119.00","S","1800","4400","","1503","RE-1","Grüße"'], sep=",", encoding="utf-8"
		)
		f = read_file("x.csv", content)
		self.assertEqual(f.header.client_number, "54321")
		self.assertEqual(get(f.rows[0][1], "Buchungstext"), "Grüße")
		self.assertEqual(parse_amount(get(f.rows[0][1], "Umsatz (ohne Soll/Haben-Kz)")), Decimal("119.00"))

	def test_column_name_variants(self):
		content = booking_file([]).replace(b'"Konto"', b'"Konto "')
		row_line = '1,00;"S";"1800";"4400";"";"0101";"";""'
		f = read_file("x.csv", content + b"\r\n" + row_line.encode())
		self.assertEqual(get(f.rows[0][1], "Konto"), "1800")

	def test_amounts(self):
		self.assertEqual(parse_amount("1234,56"), Decimal("1234.56"))
		self.assertEqual(parse_amount("1.234,56"), Decimal("1234.56"))
		self.assertEqual(parse_amount("1234.56"), Decimal("1234.56"))
		self.assertEqual(parse_amount("-5,00"), Decimal("-5.00"))
		with self.assertRaises(ValueError):
			parse_amount("")
		with self.assertRaises(ValueError):
			parse_amount("abc")

	def test_dates(self):
		h = read_file("x.csv", booking_file([])).header
		self.assertEqual(parse_booking_date("1503", h), date(2026, 3, 15))
		self.assertEqual(parse_booking_date("103", h), date(2026, 3, 1))
		self.assertEqual(parse_booking_date("15032026", h), date(2026, 3, 15))
		with self.assertRaises(ValueError):
			parse_booking_date("3102", h)  # 31 February
		with self.assertRaises(ValueError):
			parse_booking_date("", h)

	def test_fiscal_year_not_starting_in_january(self):
		h = read_file("x.csv", booking_file([], fy="20260701", start="20260701", end="20270630")).header
		self.assertEqual(parse_booking_date("1508", h), date(2026, 8, 15))
		# March is before July: it belongs to the next calendar year
		self.assertEqual(parse_booking_date("1503", h), date(2027, 3, 15))

	def test_29_february_in_fiscal_year_not_starting_in_january(self):
		# 2027 is no leap year, 2028 is: 29.02. belongs to 2028
		h = read_file("x.csv", booking_file([], fy="20270701", start="20270701", end="20280630")).header
		self.assertEqual(parse_booking_date("2902", h), date(2028, 2, 29))
		h = read_file("x.csv", booking_file([], fy="20260701", start="20260701", end="20270630")).header
		with self.assertRaises(ValueError):
			parse_booking_date("2902", h)  # 2027 is no leap year

	def test_account_length_from_header(self):
		content = booking_file([]).replace(b";4;20260101;20261231", b";5;20260101;20261231")
		self.assertEqual(read_file("x.csv", content).header.account_length, 5)

	def test_not_a_datev_file(self):
		with self.assertRaises(DatevFormatError):
			read_file("x.csv", b"a;b;c\r\n1;2;3")
		with self.assertRaises(DatevFormatError):
			read_file("x.csv", b'"EXTF";700;21')

	def test_zip(self):
		names = (
			'"EXTF";700;20;"Kontenbeschriftungen";2;;;;;;1001;54321;20260101;4;;;;;;;;;;;;;"04";;;;\r\n'
			'"Konto";"Kontenbeschriftung";"Sprach-ID"\r\n"1800";"Bank";"de-DE"'
		).encode("cp1252")
		buffer = io.BytesIO()
		with zipfile.ZipFile(buffer, "w") as archive:
			archive.writestr("EXTF_Buchungsstapel.csv", booking_file([]))
			archive.writestr("EXTF_Kontenbeschriftungen.csv", names)
			archive.writestr("readme.pdf", b"ignored")
		files = read_upload("datev.zip", buffer.getvalue())
		self.assertEqual(
			sorted(f.header.category for f in files), [CATEGORY_ACCOUNT_NAMES, CATEGORY_TRANSACTIONS]
		)
		with self.assertRaises(DatevFormatError):
			empty = io.BytesIO()
			with zipfile.ZipFile(empty, "w") as archive:
				archive.writestr("readme.pdf", b"x")
			read_upload("empty.zip", empty.getvalue())
