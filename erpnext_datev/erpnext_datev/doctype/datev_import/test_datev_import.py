# Copyright (c) 2026, ALYF GmbH and contributors
# For license information, please see license.txt

import io
import zipfile
from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe.utils import cstr, now_datetime

from erpnext_datev.erpnext_datev.report.datev.datev import download_datev_csv
from erpnext_datev.erpnext_datev.report.datev.test_datev import make_company, setup_fiscal_year
from erpnext_datev.erpnext_datev.report.datev_balance_comparison.datev_balance_comparison import (
	execute as compare,
)
from erpnext_datev.utils.datev_import import get_erpnext_totals

COMPANY = "_Test DATEV Import GmbH"
SOURCE = "_Test DATEV Export GmbH"
CONSULTANT = "1001"
CLIENT = "54321"
YEAR = cstr(now_datetime().year)

BOOKING_COLUMNS = [
	"Umsatz (ohne Soll/Haben-Kz)",
	"Soll/Haben-Kennzeichen",
	"WKZ Umsatz",
	"Konto",
	"Gegenkonto (ohne BU-Schlüssel)",
	"BU-Schlüssel",
	"Belegdatum",
	"Belegfeld 1",
	"Buchungstext",
	"KOST1 - Kostenstelle",
	"Generalumkehr (GU)",
]


def csv_line(values):
	return ";".join('"{}"'.format(str(v).replace('"', '""')) if v != "" else "" for v in values)


def header(category, name, client=CLIENT, consultant=CONSULTANT, fy_start=None, start=None, end=None):
	fy_start = fy_start or f"{YEAR}0101"
	fields = ["EXTF", "700", str(category), name, "9", f"{YEAR}0101000000000", "", "RE", "", ""]
	fields += [consultant, client, fy_start, "4", start or "", end or "", frappe.generate_hash(length=8)]
	fields += ["", "1", "0", "0", "EUR", "", "", "", "", "04", "", "", "", ""]
	return ";".join(f'"{f}"' if f and not f.isdigit() else f for f in fields)


def booking_file(rows, start=None, end=None, **kwargs):
	"""rows: dicts with keys amount, side, konto, gegen, bu, date, ref, text, kost1, gu"""
	lines = [
		header(21, "Buchungsstapel", start=start or f"{YEAR}0101", end=end or f"{YEAR}1231", **kwargs),
		csv_line(BOOKING_COLUMNS),
	]
	for r in rows:
		lines.append(
			csv_line(
				[
					r["amount"],
					r.get("side", "S"),
					r.get("currency", ""),
					r["konto"],
					r["gegen"],
					r.get("bu", ""),
					r.get("date", "1503"),
					r.get("ref", "RE-1"),
					r.get("text", "Test"),
					r.get("kost1", ""),
					r.get("gu", ""),
				]
			)
		)
	return "\r\n".join(lines).encode("cp1252")


def names_file(names):
	lines = [header(20, "Kontenbeschriftungen"), csv_line(["Konto", "Kontenbeschriftung", "Sprach-ID"])]
	lines += [csv_line([number, label, "de-DE"]) for number, label in names.items()]
	return "\r\n".join(lines).encode("cp1252")


def parties_file(parties):
	columns = ["Konto", "Name (Adressatentyp Unternehmen)", "Straße", "Postleitzahl", "Ort", "Land"]
	lines = [header(16, "Debitoren/Kreditoren"), csv_line(columns)]
	lines += [csv_line([p.get(c, "") for c in columns]) for p in parties]
	return "\r\n".join(lines).encode("cp1252")


def zip_files(files):
	buffer = io.BytesIO()
	with zipfile.ZipFile(buffer, "w") as archive:
		for name, content in files.items():
			archive.writestr(name, content)
	return buffer.getvalue()


def ensure_settings(company, client=CLIENT, consultant=CONSULTANT):
	if frappe.db.exists("DATEV Settings", company):
		settings = frappe.get_doc("DATEV Settings", company)
	else:
		settings = frappe.new_doc("DATEV Settings")
		settings.client = company
	settings.client_number = client
	settings.consultant_number = consultant
	settings.account_number_length = 4
	settings.temporary_against_account_number = "9090"
	settings.opening_against_account_number = "9000"
	settings.set("tax_rules", [])
	settings.save()
	return settings


def account(company, number):
	return frappe.db.get_value(
		"Account", {"company": company, "account_number": number, "is_group": 0}, "name"
	)


def ensure_account(company, number, name, root_type, account_type=None):
	existing = account(company, number)
	if existing:
		return existing
	parent = frappe.get_all(
		"Account",
		filters={"company": company, "root_type": root_type, "is_group": 1},
		order_by="lft asc",
		pluck="name",
		limit=1,
	)[0]
	doc = frappe.get_doc(
		{
			"doctype": "Account",
			"account_name": name,
			"account_number": number,
			"company": company,
			"parent_account": parent,
			"root_type": root_type,
			"account_type": account_type,
		}
	).insert()
	return doc.name


class DatevImportTestCase(TestCase):
	"""Every test runs in a savepoint and is rolled back afterwards."""

	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")
		setup_fiscal_year()
		cls.company = make_company(COMPANY, "_TDI")
		ensure_settings(COMPANY)

	@classmethod
	def tearDownClass(cls):
		frappe.db.rollback()

	def setUp(self):
		frappe.db.savepoint("datev_import_test")

	def tearDown(self):
		frappe.db.rollback(save_point="datev_import_test")

	def make_import(self, content, file_name="datev.zip", company=COMPANY, **kwargs):
		file_doc = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": file_name,
				"content": content,
				"is_private": 1,
			}
		).insert()
		doc = frappe.get_doc(
			{"doctype": "DATEV Import", "company": company, "import_file": file_doc.file_url, **kwargs}
		)
		doc.insert()
		return doc

	def check_and_import(self, content, **kwargs):
		doc = self.make_import(content, **kwargs)
		doc.check_file()
		self.assertEqual(doc.status, "Checked", doc.errors)
		doc.start_import()
		doc.reload()
		self.assertEqual(doc.status, "Imported", doc.errors)
		return doc

	def entries(self, doc):
		names = frappe.get_all(
			"Journal Entry", filters={"datev_import": doc.name, "docstatus": 1}, pluck="name"
		)
		return [frappe.get_doc("Journal Entry", n) for n in names]

	def gl(self, doc):
		"""{account number or party: (debit, credit)} of all entries of an import"""
		result = {}
		for je in self.entries(doc):
			for row in je.accounts:
				key = row.party or frappe.db.get_value("Account", row.account, "account_number")
				debit, credit = result.get(key, (0, 0))
				result[key] = (debit + row.debit, credit + row.credit)
		return result


class TestDatevImport(DatevImportTestCase):
	def test_automatic_account_splits_vat(self):
		# 4400 "Erlöse 19 % USt" is an automatic VAT account in SKR04
		doc = self.check_and_import(booking_file([{"amount": "119,00", "konto": "1800", "gegen": "4400"}]))
		self.assertEqual(doc.journal_entries, 1)
		self.assertEqual(self.gl(doc), {"1800": (119, 0), "4400": (0, 100), "3806": (0, 19)})

		je = self.entries(doc)[0]
		self.assertEqual(str(je.posting_date), f"{YEAR}-03-15")
		self.assertEqual(je.cheque_no, "RE-1")
		self.assertIn("line 3", je.user_remark)

	def test_tax_code_splits_vat(self):
		# 6815 office supplies, tax code 9 = input VAT 19 %
		doc = self.check_and_import(
			booking_file([{"amount": "119,00", "side": "H", "konto": "1800", "gegen": "6815", "bu": "9"}])
		)
		self.assertEqual(self.gl(doc), {"1800": (0, 119), "6815": (100, 0), "1406": (19, 0)})

	def test_tax_code_on_expense_in_konto(self):
		# expense in Konto, bank in Gegenkonto: VAT still belongs to the expense
		doc = self.check_and_import(
			booking_file([{"amount": "119,00", "side": "S", "konto": "6815", "gegen": "1800", "bu": "9"}])
		)
		self.assertEqual(self.gl(doc), {"6815": (100, 0), "1406": (19, 0), "1800": (0, 119)})

	def test_monthly_batches_in_one_zip(self):
		content = zip_files(
			{
				"EXTF_Buchungsstapel_01.csv": booking_file(
					[{"amount": "10,00", "konto": "1800", "gegen": "4400", "bu": "40", "date": "1501"}],
					start=f"{YEAR}0101",
					end=f"{YEAR}0131",
				),
				"EXTF_Buchungsstapel_02.csv": booking_file(
					[{"amount": "20,00", "konto": "1800", "gegen": "4400", "bu": "40", "date": "1502"}],
					start=f"{YEAR}0201",
					end=f"{YEAR}0228",
				),
			}
		)
		doc = self.check_and_import(content)
		self.assertEqual(doc.journal_entries, 2)
		self.assertEqual(str(doc.period_from), f"{YEAR}-01-01")
		self.assertEqual(str(doc.period_to), f"{YEAR}-02-28")
		dates = sorted(str(je.posting_date) for je in self.entries(doc))
		self.assertEqual(dates, [f"{YEAR}-01-15", f"{YEAR}-02-15"])

	def test_overlapping_period_is_blocked(self):
		# a new export of the same period is a different file (new header), but must not be imported twice
		row = {"amount": "10,00", "konto": "1800", "gegen": "4400", "bu": "40"}
		first = self.check_and_import(booking_file([row], start=f"{YEAR}0301", end=f"{YEAR}0331"))
		second = self.make_import(booking_file([row], start=f"{YEAR}0301", end=f"{YEAR}0331"))
		second.check_file()
		self.assertEqual(second.status, "Draft")
		self.assertIn(first.name, second.errors)

		# another month is fine
		third = self.make_import(
			booking_file([{**row, "date": "1504"}], start=f"{YEAR}0401", end=f"{YEAR}0430")
		)
		third.check_file()
		self.assertEqual(third.status, "Checked", third.errors)

	def test_changed_settings_after_check_fail_the_import(self):
		settings = frappe.get_doc("DATEV Settings", COMPANY)
		settings.append(
			"tax_rules", {"rule_type": "Tax Code", "key": "77", "vat_side": "Input VAT", "rate": 7}
		)
		settings.save()
		doc = self.make_import(
			booking_file([{"amount": "107,00", "side": "H", "konto": "1800", "gegen": "6815", "bu": "77"}])
		)
		doc.check_file()
		self.assertEqual(doc.status, "Checked", doc.errors)

		settings.reload()
		settings.tax_rules[0].rate = 19
		settings.save()

		doc.start_import()
		doc.reload()
		self.assertEqual(doc.status, "Failed")
		self.assertIn("Check the file again", doc.errors)
		self.assertEqual(frappe.db.count("Journal Entry", {"datev_import": doc.name}), 0)

	def test_reset_stuck_import(self):
		doc = self.make_import(booking_file([{"amount": "10,00", "konto": "1800", "gegen": "4400"}]))
		doc.check_file()
		doc.db_set("status", "Queued")  # as if the worker died
		with self.assertRaises(frappe.ValidationError):
			doc.delete()

		from erpnext_datev.erpnext_datev.doctype.datev_import import datev_import

		with patch.object(datev_import, "is_job_enqueued", return_value=True):
			with self.assertRaises(frappe.ValidationError):
				doc.reset_queued()
		with patch.object(datev_import, "is_job_enqueued", return_value=False):
			doc.reset_queued()
		doc.reload()
		self.assertEqual(doc.status, "Failed")

	def test_file_stored_in_s3(self):
		# with frappe_s3_attachment, the File has an S3 key and no local copy
		from erpnext_datev.erpnext_datev.doctype.datev_import import datev_import

		local = frappe._dict(s3_object_key=None, get_content=lambda: "local text")
		self.assertEqual(datev_import.read_file(local), b"local text")

		s3_file = frappe._dict(s3_object_key="site/private/x.zip", s3_container="bucket")
		with patch.object(datev_import, "read_from_s3", return_value=b"zip bytes") as reader:
			self.assertEqual(datev_import.read_file(s3_file), b"zip bytes")
		reader.assert_called_once_with("site/private/x.zip", "bucket")

	def test_save_without_file(self):
		doc = frappe.get_doc({"doctype": "DATEV Import", "company": COMPANY})
		with self.assertRaises(frappe.MandatoryError):
			doc.insert()

	def test_code_40_suspends_automatic(self):
		doc = self.check_and_import(
			booking_file([{"amount": "119,00", "konto": "1800", "gegen": "4400", "bu": "40"}])
		)
		self.assertEqual(self.gl(doc), {"1800": (119, 0), "4400": (0, 119)})

	def test_temporary_account_has_no_automatic(self):
		# our own DATEV export books everything against 9090
		doc = self.check_and_import(
			booking_file([{"amount": "100,00", "side": "H", "konto": "4400", "gegen": "9090"}])
		)
		self.assertEqual(self.gl(doc), {"4400": (0, 100), "9090": (100, 0)})

	def test_unknown_tax_code_blocks_import(self):
		doc = self.make_import(
			booking_file([{"amount": "10,00", "konto": "1800", "gegen": "6815", "bu": "77"}]),
			file_name="unknown-code.csv",
		)
		doc.check_file()
		self.assertEqual(doc.status, "Draft")
		self.assertIn("77", doc.errors)
		# messages name the uploaded file, not its URL
		self.assertTrue(doc.errors.startswith("unknown-code.csv line 3:"), doc.errors)
		with self.assertRaises(frappe.ValidationError):
			doc.start_import()

	def test_file_name_from_s3_url(self):
		doc = frappe.new_doc("DATEV Import")
		doc.import_file = (
			"/api/method/frappe_s3_attachment.controller.generate_file?key=a%2Fb.csv&file_name=b.csv"
		)
		with patch.object(frappe.db, "get_value", return_value="EXTF_Buchungsstapel.csv"):
			self.assertEqual(doc.get_file_name(), "EXTF_Buchungsstapel.csv")
		doc.import_file = "/private/files/datev.zip"
		with patch.object(frappe.db, "get_value", return_value=None):
			self.assertEqual(doc.get_file_name(), "datev.zip")

	def test_tax_rule_from_settings(self):
		settings = frappe.get_doc("DATEV Settings", COMPANY)
		settings.append(
			"tax_rules", {"rule_type": "Tax Code", "key": "77", "vat_side": "Input VAT", "rate": 7}
		)
		settings.save()

		doc = self.check_and_import(
			booking_file([{"amount": "107,00", "side": "H", "konto": "1800", "gegen": "6815", "bu": "77"}])
		)
		# the tax code belongs to the Gegenkonto: 6815 gets the net amount
		self.assertEqual(self.gl(doc), {"1800": (0, 107), "6815": (100, 0), "1401": (7, 0)})

	def test_automatic_account_without_rate_blocks(self):
		# 4125 (EU deliveries) is automatic, but its rate is not known
		doc = self.make_import(booking_file([{"amount": "50,00", "konto": "1800", "gegen": "4125"}]))
		doc.check_file()
		self.assertEqual(doc.status, "Draft")
		self.assertIn("4125", doc.errors)

	def test_parties_are_created(self):
		content = zip_files(
			{
				"EXTF_Buchungsstapel.csv": booking_file(
					[
						{"amount": "238,00", "konto": "10001", "gegen": "4400"},
						{"amount": "50,00", "side": "H", "konto": "70001", "gegen": "6815", "bu": "9"},
					]
				),
				"EXTF_Stammdaten.csv": parties_file(
					[
						{
							"Konto": "10001",
							"Name (Adressatentyp Unternehmen)": "Import Kunde GmbH",
							"Straße": "Hauptstraße 1",
							"Postleitzahl": "10115",
							"Ort": "Berlin",
							"Land": "DE",
						},
						{"Konto": "70001", "Name (Adressatentyp Unternehmen)": "Import Lieferant AG"},
					]
				),
			}
		)
		doc = self.check_and_import(content)
		self.assertEqual(doc.new_parties, 2)

		customer = frappe.get_doc("Customer", "Import Kunde GmbH")
		self.assertEqual(customer.accounts[0].debtor_creditor_number, "10001")
		self.assertEqual(customer.accounts[0].company, COMPANY)
		address = frappe.get_all(
			"Dynamic Link",
			filters={"parenttype": "Address", "link_doctype": "Customer", "link_name": customer.name},
			pluck="parent",
		)
		self.assertEqual(frappe.db.get_value("Address", address[0], "city"), "Berlin")

		supplier = frappe.get_doc("Supplier", "Import Lieferant AG")
		self.assertEqual(supplier.accounts[0].debtor_creditor_number, "70001")

		self.assertEqual(
			self.gl(doc),
			{
				"Import Kunde GmbH": (238, 0),
				"4400": (0, 200),
				"3806": (0, 38),
				"Import Lieferant AG": (0, 50),
				"6815": (42.02, 0),
				"1406": (7.98, 0),
			},
		)
		receivable = next(r for je in self.entries(doc) for r in je.accounts if r.party == customer.name)
		self.assertEqual(receivable.party_type, "Customer")
		self.assertEqual(receivable.account, self.company.default_receivable_account)

		# the second import finds the existing parties
		doc2 = self.make_import(
			booking_file([{"amount": "10,00", "konto": "10001", "gegen": "4400", "bu": "40"}])
		)
		doc2.check_file()
		self.assertEqual(doc2.new_parties, 0)

	def test_missing_account_is_created(self):
		content = zip_files(
			{
				"EXTF_Buchungsstapel.csv": booking_file(
					[{"amount": "10,00", "konto": "6999", "gegen": "1800"}]
				),
				"EXTF_Kontenbeschriftungen.csv": names_file({"6999": "Sonderaufwand Import"}),
			}
		)
		self.assertFalse(account(COMPANY, "6999"))
		doc = self.check_and_import(content)
		self.assertEqual(doc.new_accounts, 1)
		acc = frappe.get_doc("Account", account(COMPANY, "6999"))
		self.assertEqual(acc.account_name, "Sonderaufwand Import")
		self.assertEqual(acc.root_type, "Expense")
		self.assertEqual(
			frappe.db.get_value("Account", acc.parent_account, "account_name"), "DATEV Import (Expense)"
		)

	def test_missing_account_not_created_when_disabled(self):
		doc = self.make_import(
			booking_file([{"amount": "10,00", "konto": "6999", "gegen": "1800"}]), create_missing_accounts=0
		)
		doc.check_file()
		self.assertEqual(doc.status, "Draft")
		self.assertIn("6999", doc.errors)

	def test_opening_entry(self):
		doc = self.check_and_import(
			booking_file([{"amount": "1000,00", "konto": "1800", "gegen": "9000", "date": "0101"}])
		)
		je = self.entries(doc)[0]
		self.assertEqual(je.is_opening, "Yes")
		self.assertEqual(je.voucher_type, "Opening Entry")

	def test_reversal_swaps_sides(self):
		doc = self.check_and_import(
			booking_file([{"amount": "100,00", "konto": "1800", "gegen": "4400", "bu": "40", "gu": "1"}])
		)
		self.assertEqual(self.gl(doc), {"1800": (0, 100), "4400": (100, 0)})

	def test_same_file_twice_is_blocked(self):
		content = booking_file([{"amount": "10,00", "konto": "1800", "gegen": "4400", "bu": "40"}])
		self.check_and_import(content)
		with self.assertRaises(frappe.ValidationError):
			self.make_import(content)

	def test_wrong_client_is_blocked(self):
		doc = self.make_import(
			booking_file([{"amount": "10,00", "konto": "1800", "gegen": "4400"}], client="99999")
		)
		doc.check_file()
		self.assertEqual(doc.status, "Draft")
		self.assertIn("99999", doc.errors)

	def test_date_outside_fiscal_year_is_blocked(self):
		doc = self.make_import(
			booking_file([{"amount": "10,00", "konto": "1800", "gegen": "4400", "date": "15031990"}])
		)
		doc.check_file()
		self.assertEqual(doc.status, "Draft")
		self.assertIn("1990", doc.errors)

	def test_undo(self):
		doc = self.check_and_import(booking_file([{"amount": "119,00", "konto": "1800", "gegen": "4400"}]))
		doc.undo_import()
		doc.reload()
		self.assertEqual(doc.status, "Undone")
		self.assertFalse(self.entries(doc))
		# after undo, the same file may be imported again
		self.make_import(frappe.get_doc("File", {"file_url": doc.import_file}).get_content())

	def test_failed_import_creates_nothing(self):
		content = zip_files(
			{
				"EXTF_Buchungsstapel.csv": booking_file(
					[
						{"amount": "10,00", "konto": "6999", "gegen": "1800"},
						{"amount": "20,00", "konto": "6999", "gegen": "1800"},
					]
				),
			}
		)
		doc = self.make_import(content)
		doc.check_file()

		from erpnext_datev.utils import datev_import

		original = datev_import.make_journal_entry
		calls = []

		def fail_on_second(*args, **kwargs):
			calls.append(1)
			if len(calls) == 2:
				raise RuntimeError("simulated failure")
			return original(*args, **kwargs)

		with patch.object(datev_import, "make_journal_entry", side_effect=fail_on_second):
			doc.start_import()

		doc.reload()
		self.assertEqual(doc.status, "Failed")
		self.assertIn("simulated failure", doc.errors)
		self.assertEqual(frappe.db.count("Journal Entry", {"datev_import": doc.name}), 0)
		self.assertFalse(account(COMPANY, "6999"))

	def test_balance_comparison(self):
		doc = self.check_and_import(
			booking_file(
				[
					{"amount": "119,00", "konto": "1800", "gegen": "4400", "date": "0105"},
					{
						"amount": "119,00",
						"side": "H",
						"konto": "1800",
						"gegen": "6815",
						"bu": "9",
						"date": "0205",
					},
				],
			)
		)
		# limit the comparison to the booked days, so other test data does not count
		doc.db_set({"period_from": f"{YEAR}-05-01", "period_to": f"{YEAR}-05-02"})

		_columns, data, message, _chart, _summary = compare({"datev_import": doc.name})
		self.assertTrue(data)
		self.assertTrue(all(abs(row["difference"]) < 0.005 for row in data), data)
		self.assertIn("All accounts match", message)

		# a booking that is only in ERPNext shows up as a difference
		je = frappe.new_doc("Journal Entry")
		je.company = COMPANY
		je.posting_date = f"{YEAR}-05-02"
		je.append("accounts", {"account": account(COMPANY, "1800"), "debit_in_account_currency": 5})
		je.append(
			"accounts",
			{
				"account": account(COMPANY, "6815"),
				"credit_in_account_currency": 5,
				"cost_center": self.company.cost_center,
			},
		)
		je.submit()
		_columns, data, message, _chart, _summary = compare({"datev_import": doc.name, "only_differences": 1})
		self.assertEqual(sorted(row["datev_account"] for row in data), ["1800", "6815"])


class TestDatevRoundTrip(DatevImportTestCase):
	"""Export a period with the DATEV report, import it into an empty company, compare the ledgers."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.source = make_company(SOURCE, "_TDE")
		ensure_settings(SOURCE)

	def test_round_trip(self):
		source = self.source
		bank = ensure_account(SOURCE, "1800", "Bank", "Asset", "Bank")
		revenue = ensure_account(SOURCE, "4400", "Erlöse 19 % USt", "Income")
		vat = ensure_account(SOURCE, "3806", "Umsatzsteuer 19 %", "Liability", "Tax")
		expense = ensure_account(SOURCE, "6815", "Bürobedarf", "Expense")
		equity = ensure_account(SOURCE, "2000", "Festkapital", "Equity")

		customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": "Round Trip Kunde " + frappe.generate_hash(length=6),
				"customer_type": "Company",
				"accounts": [
					{
						"company": SOURCE,
						"account": source.default_receivable_account,
						"debtor_creditor_number": "10010",
					}
				],
			}
		).insert()

		def journal_entry(date, rows, is_opening="No"):
			je = frappe.new_doc("Journal Entry")
			je.company = SOURCE
			je.posting_date = f"{YEAR}-{date}"
			je.is_opening = is_opening
			je.voucher_type = "Opening Entry" if is_opening == "Yes" else "Journal Entry"
			for acc, debit, credit, party in rows:
				row = {
					"account": acc,
					"debit_in_account_currency": debit,
					"credit_in_account_currency": credit,
					"cost_center": source.cost_center,
				}
				if party:
					row.update({"party_type": "Customer", "party": party})
				je.append("accounts", row)
			je.submit()

		journal_entry("06-01", [(bank, 5000, 0, None), (equity, 0, 5000, None)], is_opening="Yes")
		journal_entry(
			"06-02",
			[
				(source.default_receivable_account, 119, 0, customer.name),
				(revenue, 0, 100, None),
				(vat, 0, 19, None),
			],
		)
		journal_entry(
			"06-03", [(bank, 119, 0, None), (source.default_receivable_account, 0, 119, customer.name)]
		)
		journal_entry("06-04", [(expense, 30, 0, None), (bank, 0, 30, None)])

		frappe.response.pop("filecontent", None)
		download_datev_csv({"company": SOURCE, "from_date": f"{YEAR}-06-01", "to_date": f"{YEAR}-06-04"})
		content = frappe.response.pop("filecontent")

		doc = self.check_and_import(content)
		# one Journal Entry per DATEV line = per GL Entry of the source
		self.assertEqual(doc.journal_entries, 9)
		# the existing customer is linked to the new company, not duplicated
		customer.reload()
		self.assertEqual(
			{(row.company, row.debtor_creditor_number) for row in customer.accounts},
			{(SOURCE, "10010"), (COMPANY, "10010")},
		)

		source_totals = get_erpnext_totals(SOURCE, f"{YEAR}-06-01", f"{YEAR}-06-04")
		target_totals = get_erpnext_totals(COMPANY, f"{YEAR}-06-01", f"{YEAR}-06-04")
		for key, value in source_totals.items():
			self.assertEqual(target_totals.get(key), value, key)
		# the temporary and opening accounts of the export net to zero
		for key in set(target_totals) - set(source_totals):
			debit, credit = target_totals[key]
			self.assertEqual(debit, credit, key)

		_columns, data, _message, _chart, _summary = compare(
			{"datev_import": doc.name, "only_differences": 1}
		)
		self.assertEqual(data, [])
