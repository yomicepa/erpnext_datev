"""
Read files in the DATEV format (EXTF / DTVF).

Pure parsing, no database access. A DATEV file is a CSV file:

- line 1: header with meta data (fiscal year start, account length, ...)
- line 2: column names
- line 3+: data rows

Columns are looked up by name, so different format versions work.
"""

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

CATEGORY_TRANSACTIONS = 21
CATEGORY_ACCOUNT_NAMES = 20
CATEGORY_DEBTORS_CREDITORS = 16

CATEGORY_BY_NAME = {
	"buchungsstapel": CATEGORY_TRANSACTIONS,
	"kontenbeschriftungen": CATEGORY_ACCOUNT_NAMES,
	"debitoren/kreditoren": CATEGORY_DEBTORS_CREDITORS,
}


class DatevFormatError(Exception):
	"""The file is not a readable DATEV file."""


@dataclass
class DatevHeader:
	format_type: str  # EXTF (other software) or DTVF (DATEV)
	category: int
	format_name: str
	consultant_number: str
	client_number: str
	fiscal_year_start: date | None
	account_length: int
	date_from: date | None
	date_to: date | None
	currency: str
	skr: str
	description: str


@dataclass
class DatevFile:
	file_name: str
	header: DatevHeader
	# list of (line number, row as dict with normalized column names)
	rows: list = field(default_factory=list)


def normalize(name: str) -> str:
	"""Column names differ slightly between versions ("Basis-Umsatz" vs. "Basisumsatz")."""
	return re.sub(r"[^0-9a-zäöüß]", "", (name or "").lower())


def decode(content: bytes) -> str:
	"""DATEV uses Windows "ANSI" (cp1252); other software often writes UTF-8."""
	try:
		return content.decode("utf-8-sig")
	except UnicodeDecodeError:
		return content.decode("cp1252", errors="replace")


def read_upload(file_name: str, content: bytes) -> list[DatevFile]:
	"""Read a zip archive or a single CSV file. Returns only DATEV files."""
	if zipfile.is_zipfile(io.BytesIO(content)):
		files = []
		with zipfile.ZipFile(io.BytesIO(content)) as archive:
			for info in archive.infolist():
				if info.is_dir() or not info.filename.lower().endswith((".csv", ".txt")):
					continue
				files.append(read_file(info.filename, archive.read(info)))
		if not files:
			raise DatevFormatError("The zip file contains no CSV files.")
		return files

	return [read_file(file_name, content)]


def read_file(file_name: str, content: bytes) -> DatevFile:
	text = decode(content)
	lines = text.splitlines()
	if len(lines) < 2:
		raise DatevFormatError(f"{file_name}: the file has no column names.")

	separator = ";" if lines[0].count(";") >= lines[0].count(",") else ","
	reader = csv.reader(io.StringIO(text), delimiter=separator, quotechar='"')
	try:
		header_fields = next(reader)
		column_names = next(reader)
	except StopIteration as e:
		raise DatevFormatError(f"{file_name}: the file has no column names.") from e

	header = parse_header(file_name, header_fields)
	columns = [normalize(c) for c in column_names]

	datev_file = DatevFile(file_name=file_name, header=header)
	for line_number, values in enumerate(reader, start=3):
		if not any(v.strip() for v in values):
			continue
		row = {}
		for i, value in enumerate(values):
			if i < len(columns) and columns[i] and columns[i] not in row:
				row[columns[i]] = value.strip()
		datev_file.rows.append((line_number, row))

	return datev_file


def parse_header(file_name: str, fields: list[str]) -> DatevHeader:
	fields = [f.strip() for f in fields] + [""] * 40

	format_type = fields[0].upper()
	if format_type not in ("EXTF", "DTVF"):
		raise DatevFormatError(f"{file_name}: not a DATEV file (the first value must be EXTF or DTVF).")

	format_name = fields[3]
	category = to_int(fields[2])
	if category is None:
		category = CATEGORY_BY_NAME.get(format_name.lower())
	if category is None:
		raise DatevFormatError(f"{file_name}: unknown DATEV data category '{fields[2]}'.")

	return DatevHeader(
		format_type=format_type,
		category=category,
		format_name=format_name,
		consultant_number=fields[10],
		client_number=fields[11],
		fiscal_year_start=parse_long_date(fields[12]),
		account_length=to_int(fields[13]) or 4,
		date_from=parse_long_date(fields[14]),
		date_to=parse_long_date(fields[15]),
		description=fields[16],
		currency=fields[21] or "EUR",
		skr=fields[26],
	)


def to_int(value: str) -> int | None:
	try:
		return int(value)
	except TypeError, ValueError:
		return None


def parse_long_date(value: str) -> date | None:
	"""YYYYMMDD"""
	value = (value or "").strip()
	if not re.fullmatch(r"\d{8}", value):
		return None
	try:
		return date(int(value[:4]), int(value[4:6]), int(value[6:]))
	except ValueError:
		return None


def parse_amount(value: str) -> Decimal:
	"""DATEV uses a decimal comma, e.g. "1234,56". Raises ValueError."""
	value = (value or "").strip().replace(" ", "")
	if not value:
		raise ValueError("empty amount")
	if "," in value:
		value = value.replace(".", "").replace(",", ".")
	try:
		return Decimal(value)
	except InvalidOperation as e:
		raise ValueError(f"invalid amount '{value}'") from e


def parse_booking_date(value: str, header: DatevHeader) -> date:
	"""
	Belegdatum is TTMM (no year) or TTMMJJJJ. Raises ValueError.

	The year comes from the header: the batch period, else the fiscal year.
	If day and month are before the start of that period, the date belongs to
	the next calendar year (fiscal year not starting in January).
	"""
	value = (value or "").strip()
	if re.fullmatch(r"\d{3}", value):
		value = "0" + value
	if re.fullmatch(r"\d{8}", value):
		return date(int(value[4:]), int(value[2:4]), int(value[:2]))
	if not re.fullmatch(r"\d{4}", value):
		raise ValueError(f"invalid date '{value}'")

	day, month = int(value[:2]), int(value[2:])
	start = header.date_from or header.fiscal_year_start
	if not start:
		raise ValueError("the file header has no fiscal year start")

	# decide the year first: 29 February only exists in leap years
	year = start.year if (month, day) >= (start.month, start.day) else start.year + 1
	return date(year, month, day)


def get(row: dict, *names: str) -> str:
	"""Value of the first column that exists in the row."""
	for name in names:
		value = row.get(normalize(name))
		if value is not None:
			return value
	return ""
