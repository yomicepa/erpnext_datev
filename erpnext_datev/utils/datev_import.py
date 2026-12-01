"""
Import DATEV files (bookings, account names, debtors/creditors) into ERPNext.

Two steps:

1. `build_plan` reads the files and checks everything against the company.
   Nothing is written. The result lists the accounts and parties that will be
   created, the bookings (one Journal Entry per DATEV line), the totals per
   account, and all errors and warnings.
2. `execute_plan` creates the accounts, parties and Journal Entries.

Account numbers, tax codes and tax accounts are data (company accounts and
DATEV Settings), never fixed values in the code, so every company can use its
own numbers.
"""

import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _

from erpnext_datev.utils.datev_reader import (
	CATEGORY_ACCOUNT_NAMES,
	CATEGORY_DEBTORS_CREDITORS,
	CATEGORY_TRANSACTIONS,
	DatevFormatError,
	get,
	parse_amount,
	parse_booking_date,
	read_upload,
)

OUTPUT_VAT = "Output VAT"
INPUT_VAT = "Input VAT"
CENT = Decimal("0.01")
# DATEV opening balance accounts ("Saldenvorträge"): 9000 - 9009
OPENING_ACCOUNTS = range(9000, 9010)
# DATEV "Summenvortragskonto": bookings against it have no VAT automatic
NO_AUTOMATIC_ACCOUNT = "9090"
# keep the stored messages readable
MAX_MESSAGES = 200


@dataclass
class Target:
	"""Where one side of a DATEV booking goes in ERPNext."""

	key: str  # DATEV account number (personal account number for parties)
	account_number: str = ""  # ERPNext account number of the GL account (if known)
	party_type: str = ""
	party_number: str = ""
	party: str = ""  # ERPNext party name, if it exists already


@dataclass
class Booking:
	line: int
	file_name: str
	posting_date: object
	is_opening: bool
	reference: str
	remark: str
	cost_center: str
	# list of (Target, debit, credit)
	lines: list = field(default_factory=list)


@dataclass
class ImportPlan:
	header: object = None
	skr: str = ""
	period_from: object = None
	period_to: object = None
	errors: list = field(default_factory=list)
	warnings: list = field(default_factory=list)
	new_accounts: dict = field(default_factory=dict)  # number -> {account_name, root_type}
	new_parties: dict = field(default_factory=dict)  # number -> {party_type, party_name, address}
	bookings: list = field(default_factory=list)
	totals: dict = field(default_factory=lambda: defaultdict(lambda: [Decimal(0), Decimal(0)]))

	def error(self, message):
		if len(self.errors) < MAX_MESSAGES:
			self.errors.append(message)
		elif len(self.errors) == MAX_MESSAGES:
			self.errors.append(_("... more errors not shown."))

	def warn(self, message):
		if len(self.warnings) < MAX_MESSAGES:
			self.warnings.append(message)
		elif len(self.warnings) == MAX_MESSAGES:
			self.warnings.append(_("... more warnings not shown."))


def load_skr_data():
	path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "datev_skr.json")
	with open(path, encoding="utf-8") as f:
		return json.load(f)


class Planner:
	def __init__(
		self, company: str, file_name: str, content: bytes, create_accounts=True, create_parties=True
	):
		self.company = company
		self.file_name = file_name
		self.content = content
		self.create_accounts = create_accounts
		self.create_parties = create_parties
		self.plan = ImportPlan()
		self.company_doc = frappe.get_cached_doc("Company", company)
		self.settings = (
			frappe.get_doc("DATEV Settings", company) if frappe.db.exists("DATEV Settings", company) else None
		)

	# ------------------------------------------------------------------ setup

	def build(self) -> ImportPlan:
		try:
			files = read_upload(self.file_name, self.content)
		except (DatevFormatError, ValueError) as e:
			self.plan.error(str(e))
			return self.plan

		bookings = [f for f in files if f.header.category == CATEGORY_TRANSACTIONS]
		names = [f for f in files if f.header.category == CATEGORY_ACCOUNT_NAMES]
		parties = [f for f in files if f.header.category == CATEGORY_DEBTORS_CREDITORS]

		if not bookings:
			self.plan.error(_("No booking file (Buchungsstapel) found."))
			return self.plan

		self.plan.header = bookings[0].header
		self.header = bookings[0].header
		if not self.check_headers(files):
			return self.plan

		self.account_length = self.header.account_length
		self.plan.skr = self.get_skr()
		self.skr_data = load_skr_data().get(self.plan.skr, {})
		self.load_company_data()
		self.load_tax_rules()

		self.account_labels = {}
		for f in names:
			for _line, row in f.rows:
				number = get(row, "Konto")
				if number:
					self.account_labels[self.clean(number)] = get(row, "Kontenbeschriftung")

		self.party_master = {}
		for f in parties:
			for _line, row in f.rows:
				number = get(row, "Konto")
				if number:
					self.party_master[self.clean(number)] = row

		self.missing_fiscal_years = set()
		for f in bookings:
			for line, row in f.rows:
				self.plan_row(f.file_name, line, row, f.header)

		# the import period covers all booking files (e.g. one batch per month)
		starts = [f.header.date_from for f in bookings if f.header.date_from]
		ends = [f.header.date_to for f in bookings if f.header.date_to]
		dates = [b.posting_date for b in self.plan.bookings]
		self.plan.period_from = min(starts + dates) if starts or dates else None
		self.plan.period_to = max(ends + dates) if ends or dates else None

		self.check_balance()
		return self.plan

	def check_headers(self, files) -> bool:
		ok = True
		for f in files:
			h = f.header
			if (h.consultant_number, h.client_number) != (
				self.header.consultant_number,
				self.header.client_number,
			):
				self.plan.error(
					_(
						"{0}: consultant/client number {1}/{2} differs from the booking file ({3}/{4})."
					).format(
						f.file_name,
						h.consultant_number,
						h.client_number,
						self.header.consultant_number,
						self.header.client_number,
					)
				)
				ok = False
			if h.category == CATEGORY_TRANSACTIONS:
				if h.fiscal_year_start != self.header.fiscal_year_start:
					self.plan.error(
						_(
							"{0}: the fiscal year start differs from the first booking file. Import one fiscal year per file."
						).format(f.file_name)
					)
					ok = False
				if (h.currency or "EUR") != self.company_doc.default_currency:
					self.plan.error(
						_("{0}: the file currency {1} differs from the company currency {2}.").format(
							f.file_name, h.currency, self.company_doc.default_currency
						)
					)
					ok = False

		if self.settings:
			for label, expected, actual in (
				(_("consultant number"), self.settings.consultant_number, self.header.consultant_number),
				(_("client number"), self.settings.client_number, self.header.client_number),
			):
				if expected and actual and str(expected).strip() != str(actual).strip():
					self.plan.error(
						_(
							"The file's {0} {1} does not match DATEV Settings ({2}). Is this the right company?"
						).format(label, actual, expected)
					)
					ok = False

		if not self.header.fiscal_year_start:
			self.plan.error(_("The booking file header has no fiscal year start."))
			ok = False

		return ok

	def get_skr(self) -> str:
		skr = (self.header.skr or "").strip().strip('"')
		if skr in ("03", "04"):
			return skr
		coa = self.company_doc.chart_of_accounts or ""
		if "SKR04" in coa:
			return "04"
		if "SKR03" in coa:
			return "03"
		return skr

	def load_company_data(self):
		self.accounts = {}  # account_number -> dict
		for acc in frappe.get_all(
			"Account",
			filters={"company": self.company, "is_group": 0},
			fields=["name", "account_number", "account_type", "root_type", "disabled", "account_currency"],
		):
			if acc.account_number:
				self.accounts[acc.account_number.strip()] = acc

		self.parties = {}  # debtor/creditor number -> (party_type, party, account)
		for party_type in ("Customer", "Supplier"):
			for row in frappe.get_all(
				"Party Account",
				filters={
					"parenttype": party_type,
					"company": self.company,
					"debtor_creditor_number": ["is", "set"],
				},
				fields=["parent", "account", "debtor_creditor_number"],
			):
				self.parties[row.debtor_creditor_number.strip()] = (party_type, row.parent, row.account)

	def load_tax_rules(self):
		self.tax_codes = {code: tuple(v) for code, v in self.skr_data.get("tax_codes", {}).items()}
		self.automatic = {num: tuple(v) for num, v in self.skr_data.get("automatic_accounts", {}).items()}
		self.tax_accounts = dict(self.skr_data.get("tax_accounts", {}))
		self.tax_account_override = {}

		for rule in (self.settings.get("tax_rules") or []) if self.settings else []:
			key = (rule.key or "").strip()
			if not key:
				continue
			side = rule.vat_side if rule.vat_side in (OUTPUT_VAT, INPUT_VAT) else None
			value = (side, float(rule.rate or 0) if side else 0.0)
			if rule.rule_type == "Automatic Account":
				self.automatic[self.chart_key(key)] = value
			else:
				self.tax_codes[key] = value
			if rule.tax_account and side:
				self.tax_account_override[(rule.rule_type, key)] = rule.tax_account

	# ---------------------------------------------------------------- helpers

	@staticmethod
	def clean(number: str) -> str:
		number = (number or "").strip().strip('"')
		return number.lstrip("0") or ("0" if number else "")

	def chart_key(self, number: str) -> str:
		"""First four digits of a G/L account number, as used in the SKR charts."""
		padded = self.clean(number).zfill(self.account_length)
		return padded[:4]

	def is_personal(self, number: str) -> bool:
		return len(self.clean(number)) == self.account_length + 1

	def personal_type(self, number: str) -> str:
		value = int(self.clean(number))
		return "Customer" if value < 7 * 10**self.account_length else "Supplier"

	def find_account(self, number: str):
		number = self.clean(number)
		for candidate in (number, number.zfill(self.account_length), number.zfill(4)):
			if candidate in self.accounts:
				return candidate, self.accounts[candidate]
		return None, None

	def root_type_for(self, number: str):
		n = int(self.chart_key(number))
		if self.plan.skr == "04":
			ranges = [
				(0, 1999, "Asset"),
				(2000, 2999, "Equity"),
				(3000, 3999, "Liability"),
				(4000, 4999, "Income"),
				(5000, 7999, "Expense"),
				(9000, 9999, "Equity"),
			]
		elif self.plan.skr == "03":
			ranges = [
				(0, 599, "Asset"),
				(600, 799, "Liability"),
				(800, 899, "Equity"),
				(900, 999, "Liability"),
				(1000, 1599, "Asset"),
				(1600, 1799, "Liability"),
				(1800, 1999, "Equity"),
				(2000, 2599, "Expense"),
				(2600, 2799, "Income"),
				(2800, 4999, "Expense"),
				(7000, 7999, "Asset"),
				(8000, 8999, "Income"),
				(9000, 9999, "Equity"),
			]
		else:
			return None
		for start, end, root_type in ranges:
			if start <= n <= end:
				return root_type
		return None

	def is_financial(self, number: str) -> bool:
		"""Bank or cash account: by its ERPNext account type, else by the SKR number range."""
		_found, account = self.find_account(number)
		if account and account.account_type in ("Bank", "Cash"):
			return True
		n = int(self.chart_key(number))
		if self.plan.skr == "04":
			return 1600 <= n <= 1899
		if self.plan.skr == "03":
			return 1000 <= n <= 1299
		return False

	def is_opening_account(self, number: str) -> bool:
		if self.is_personal(number):
			return False
		opening = self.settings and self.clean(self.settings.opening_against_account_number or "")
		if opening and self.clean(number) == opening:
			return True
		return (
			len(self.clean(number)) <= self.account_length and int(self.chart_key(number)) in OPENING_ACCOUNTS
		)

	def is_no_automatic_account(self, number: str) -> bool:
		temporary = self.settings and self.clean(self.settings.temporary_against_account_number or "")
		number = self.clean(number)
		return number == temporary or (
			len(number) <= self.account_length and self.chart_key(number) == NO_AUTOMATIC_ACCOUNT
		)

	# ---------------------------------------------------------------- targets

	def gl_target(self, number: str, where: str, row: dict):
		"""Target for a G/L account number. Creates a plan entry if the account is missing."""
		number = self.clean(number)
		found, account = self.find_account(number)
		if account:
			if account.disabled:
				self.plan.error(_("{0}: account {1} is disabled.").format(where, account.name))
				return None
			if account.account_currency and account.account_currency != self.company_doc.default_currency:
				self.plan.error(
					_("{0}: account {1} is in currency {2}; only the company currency is supported.").format(
						where, account.name, account.account_currency
					)
				)
				return None
			if account.account_type in ("Receivable", "Payable"):
				return self.party_from_row(found, account, where, row)
			return Target(key=found, account_number=found)

		key = number.zfill(self.account_length)
		if key not in self.plan.new_accounts:
			if not self.create_accounts:
				self.plan.error(_("{0}: account {1} does not exist.").format(where, number))
				return None
			root_type = self.root_type_for(number)
			if not root_type:
				self.plan.error(
					_(
						"{0}: account {1} does not exist and its type is unknown (chart SKR{2}). Create it first."
					).format(where, number, self.plan.skr or "?")
				)
				return None
			label = self.account_labels.get(number) or _("DATEV account {0}").format(key)
			self.plan.new_accounts[key] = {"account_name": label[:140], "root_type": root_type}
		return Target(key=key, account_number=key)

	def party_from_row(self, account_number, account, where, row):
		"""A receivable/payable G/L account needs a party: take it from the Beleginfo columns."""
		party_type = "Customer" if account.account_type == "Receivable" else "Supplier"
		number_label = "debitorennummer" if party_type == "Customer" else "kreditorennummer"
		number = name = ""
		for i in range(1, 9):
			art = get(row, f"Beleginfo - Art {i}").lower()
			content = get(row, f"Beleginfo - Inhalt {i}")
			if art == number_label and content:
				number = self.clean(content)
			elif art == party_type.lower() and content:
				name = content

		if number:
			target = self.party_target(number, where, party_type)
			if target:
				target.account_number = account_number
			return target

		if name and frappe.db.exists(party_type, name):
			return Target(
				key=account_number, account_number=account_number, party_type=party_type, party=name
			)

		self.plan.error(
			_(
				"{0}: account {1} is a receivable/payable account and needs a customer or supplier, but the line has none."
			).format(where, account.name)
		)
		return None

	def party_target(self, number: str, where: str, party_type: str | None = None):
		number = self.clean(number)
		if number in self.parties:
			found_type, party, _account = self.parties[number]
			return Target(key=number, party_type=found_type, party_number=number, party=party)

		party_type = party_type or self.personal_type(number)
		if number not in self.plan.new_parties:
			if not self.create_parties:
				self.plan.error(_("{0}: no customer or supplier with number {1}.").format(where, number))
				return None
			master = self.party_master.get(number)
			if master:
				party_name = (
					get(master, "Name (Adressatentyp Unternehmen)")
					or " ".join(
						p
						for p in (
							get(master, "Vorname (Adressatentyp natürl. Person)"),
							get(master, "Name (Adressatentyp natürl. Person)"),
						)
						if p
					)
					or get(master, "Name (Adressatentyp keine Angabe)")
					or get(master, "Kurzbezeichnung")
				)
				is_company = bool(get(master, "Name (Adressatentyp Unternehmen)"))
				address = {
					"street": get(master, "Straße"),
					"pincode": get(master, "Postleitzahl"),
					"city": get(master, "Ort"),
					"country": get(master, "Land"),
				}
			else:
				party_name = ""
				is_company = True
				address = {}
				self.plan.warn(
					_(
						"{0}: number {1} is not in the customer/supplier file; it is created with a placeholder name."
					).format(where, number)
				)
			if not party_name:
				party_name = (_("Debtor {0}") if party_type == "Customer" else _("Creditor {0}")).format(
					number
				)
			self.plan.new_parties[number] = {
				"party_type": party_type,
				"party_name": party_name[:140],
				"is_company": is_company,
				"address": address,
			}
		return Target(key=number, party_type=self.plan.new_parties[number]["party_type"], party_number=number)

	def target(self, number: str, where: str, row: dict):
		number = self.clean(number)
		if not number:
			self.plan.error(_("{0}: account number is missing.").format(where))
			return None
		if not number.isdigit():
			self.plan.error(_("{0}: invalid account number '{1}'.").format(where, number))
			return None
		if len(number) > self.account_length + 1:
			self.plan.error(
				_("{0}: account number {1} is longer than the account length {2} allows.").format(
					where, number, self.account_length
				)
			)
			return None
		if self.is_personal(number):
			return self.party_target(number, where)
		return self.gl_target(number, where, row)

	# -------------------------------------------------------------------- tax

	def tax_rule(self, row, konto, gegenkonto, where):
		"""
		Return (taxed side, vat side, rate, tax account number) or None.

		taxed side is "konto" or "gegenkonto": the account that gets the net amount.
		"""
		code = get(row, "BU-Schlüssel").strip()
		if code == "40":
			return None  # "Aufhebung der Automatik": book as if no automatic account

		if code:
			rule = self.tax_codes.get(code)
			if rule is None:
				self.plan.error(
					_(
						"{0}: unknown tax code (BU-Schlüssel) {1}. Add it to the tax rules in DATEV Settings."
					).format(where, code)
				)
				return False
			side, rate = rule
			if not side or not rate:
				return None
			# VAT belongs to the revenue/expense side: not a customer/supplier, not bank/cash.
			# If both qualify, DATEV's convention applies: the code belongs to the Gegenkonto.
			candidates = [
				taxed
				for taxed, number in (("gegenkonto", gegenkonto), ("konto", konto))
				if not self.is_personal(number) and not self.is_financial(number)
			]
			if not candidates:
				self.plan.error(
					_("{0}: tax code {1} on a line without a revenue or expense account ({2} / {3}).").format(
						where, code, konto, gegenkonto
					)
				)
				return False
			return (
				candidates[0],
				side,
				Decimal(str(rate)),
				self.tax_account(("Tax Code", code), side, rate, where),
			)

		if self.is_no_automatic_account(konto) or self.is_no_automatic_account(gegenkonto):
			return None

		found = []
		for taxed, number in (("konto", konto), ("gegenkonto", gegenkonto)):
			if self.is_personal(number):
				continue
			key = self.chart_key(number)
			if key in self.automatic:
				found.append((taxed, number, key, self.automatic[key]))

		if not found:
			return None
		if len(found) > 1:
			self.plan.error(_("{0}: both accounts are automatic VAT accounts.").format(where))
			return False

		taxed, number, key, (side, rate) = found[0]
		if rate is None:
			self.plan.error(
				_(
					"{0}: account {1} is an automatic VAT account, but its VAT rate is unknown. Add a tax rule for it in DATEV Settings."
				).format(where, number)
			)
			return False
		if not side or not rate:
			return None
		return (
			taxed,
			side,
			Decimal(str(rate)),
			self.tax_account(("Automatic Account", key), side, rate, where),
		)

	def tax_account(self, rule_key, side, rate, where):
		override = self.tax_account_override.get(rule_key)
		if override:
			return frappe.db.get_value("Account", override, "account_number") or override
		rate_key = f"{side}|{float(rate):g}"
		number = self.tax_accounts.get(rate_key)
		if not number:
			self.plan.error(
				_("{0}: no tax account for {1} {2} %. Set one in the tax rules of DATEV Settings.").format(
					where, _(side), rate
				)
			)
			return None
		return number

	# ---------------------------------------------------------------- booking

	def plan_row(self, file_name, line, row, header):
		"""Plan one DATEV line. `header` is the header of the line's own file (batch)."""
		where = _("{0} line {1}").format(file_name, line)
		errors_before = len(self.plan.errors)

		try:
			amount = parse_amount(get(row, "Umsatz (ohne Soll/Haben-Kz)", "Umsatz"))
		except ValueError as e:
			self.plan.error(f"{where}: {e}")
			return

		currency = get(row, "WKZ Umsatz")
		if currency and currency != self.company_doc.default_currency:
			base = get(row, "Basis-Umsatz", "Basisumsatz")
			base_currency = get(row, "WKZ Basis-Umsatz", "WKZ Basisumsatz")
			if base and (not base_currency or base_currency == self.company_doc.default_currency):
				try:
					amount = parse_amount(base)
				except ValueError as e:
					self.plan.error(f"{where}: {e}")
					return
			else:
				self.plan.error(
					_("{0}: amount in {1} without an amount in {2} (Basis-Umsatz).").format(
						where, currency, self.company_doc.default_currency
					)
				)
				return

		debit_side = get(row, "Soll/Haben-Kennzeichen").upper() or "S"
		if debit_side not in ("S", "H"):
			self.plan.error(_("{0}: invalid debit/credit sign '{1}'.").format(where, debit_side))
			return
		if amount < 0:
			amount = -amount
			debit_side = "H" if debit_side == "S" else "S"
		if get(row, "Generalumkehr (GU)", "Generalumkehr").upper() in ("1", "G"):
			# reversal: book on the opposite side
			debit_side = "H" if debit_side == "S" else "S"

		amount = amount.quantize(CENT, ROUND_HALF_UP)
		if not amount:
			self.plan.warn(_("{0}: amount is zero, line skipped.").format(where))
			return

		try:
			posting_date = parse_booking_date(get(row, "Belegdatum"), header)
		except ValueError as e:
			self.plan.error(f"{where}: {e}")
			return
		if header.date_from and header.date_to and not (header.date_from <= posting_date <= header.date_to):
			self.plan.error(
				_("{0}: date {1} is outside the batch period {2} - {3}.").format(
					where, posting_date, header.date_from, header.date_to
				)
			)
			return
		self.check_fiscal_year(posting_date, where)

		konto = self.clean(get(row, "Konto"))
		gegenkonto = self.clean(get(row, "Gegenkonto (ohne BU-Schlüssel)", "Gegenkonto"))
		konto_target = self.target(konto, where, row)
		gegen_target = self.target(gegenkonto, where, row)
		tax = self.tax_rule(row, konto, gegenkonto, where) if konto and gegenkonto else None
		if konto_target is None or gegen_target is None or tax is False:
			return

		tax_target = None
		if tax:
			taxed, _side, rate, tax_number = tax
			if tax_number is None:
				return
			tax_target = self.gl_target(tax_number, where, row)
			if tax_target is None:
				return

		if len(self.plan.errors) > errors_before:
			return

		booking = Booking(
			line=line,
			file_name=file_name,
			posting_date=posting_date,
			is_opening=self.is_opening_account(konto) or self.is_opening_account(gegenkonto),
			reference=get(row, "Belegfeld 1")[:140],
			remark=get(row, "Buchungstext"),
			cost_center=get(row, "KOST1 - Kostenstelle", "KOST1"),
		)

		def add(target, debit_side_flag, value):
			if not value:
				return
			if debit_side_flag:
				booking.lines.append((target, value, Decimal(0)))
				self.plan.totals[target.key][0] += value
			else:
				booking.lines.append((target, Decimal(0), value))
				self.plan.totals[target.key][1] += value

		konto_debit = debit_side == "S"
		if not tax:
			add(konto_target, konto_debit, amount)
			add(gegen_target, not konto_debit, amount)
		else:
			net = (amount * 100 / (100 + rate)).quantize(CENT, ROUND_HALF_UP)
			vat = amount - net
			if taxed == "konto":
				add(konto_target, konto_debit, net)
				add(tax_target, konto_debit, vat)
				add(gegen_target, not konto_debit, amount)
			else:
				add(konto_target, konto_debit, amount)
				add(gegen_target, not konto_debit, net)
				add(tax_target, not konto_debit, vat)

		self.plan.bookings.append(booking)

	def check_fiscal_year(self, posting_date, where):
		from erpnext.accounts.utils import get_fiscal_year

		key = (posting_date.year, posting_date.month)
		if key in self.missing_fiscal_years:
			return
		if not get_fiscal_year(posting_date, company=self.company, boolean=True, raise_on_missing=False):
			self.missing_fiscal_years.add(key)
			self.plan.error(
				_(
					"{0}: there is no fiscal year for {1} in company {2}. Create the fiscal year first."
				).format(where, posting_date, self.company)
			)

	def check_balance(self):
		debit = sum(v[0] for v in self.plan.totals.values())
		credit = sum(v[1] for v in self.plan.totals.values())
		if debit != credit:
			self.plan.error(_("Debit {0} and credit {1} of the file are not equal.").format(debit, credit))


def build_plan(company, file_name, content, create_accounts=True, create_parties=True) -> ImportPlan:
	return Planner(company, file_name, content, create_accounts, create_parties).build()


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def execute_plan(plan: ImportPlan, company: str, import_name: str) -> int:
	"""Create accounts, parties and Journal Entries. Returns the number of Journal Entries."""
	company_doc = frappe.get_cached_doc("Company", company)

	for number, info in sorted(plan.new_accounts.items()):
		create_account(company_doc, number, info)

	account_names = {
		acc.account_number.strip(): acc.name
		for acc in frappe.get_all(
			"Account",
			filters={"company": company, "is_group": 0, "account_number": ["is", "set"]},
			fields=["name", "account_number"],
		)
	}

	for number, info in sorted(plan.new_parties.items()):
		create_party(company_doc, number, info)

	parties = {}
	for party_type in ("Customer", "Supplier"):
		for row in frappe.get_all(
			"Party Account",
			filters={"parenttype": party_type, "company": company, "debtor_creditor_number": ["is", "set"]},
			fields=["parent", "account", "debtor_creditor_number"],
		):
			parties[row.debtor_creditor_number.strip()] = (party_type, row.parent, row.account)

	cost_centers = {}
	for cc in frappe.get_all(
		"Cost Center",
		filters={"company": company, "is_group": 0},
		fields=["name", "cost_center_number", "cost_center_name"],
	):
		for key in (cc.cost_center_number, cc.cost_center_name):
			if key:
				cost_centers.setdefault(key.strip(), cc.name)

	count = 0
	for booking in plan.bookings:
		make_journal_entry(company_doc, booking, import_name, account_names, parties, cost_centers)
		count += 1

	return count


def get_import_group(company_doc, root_type):
	"""Group account under which new accounts of this root type are created."""
	account_name = f"DATEV Import ({root_type})"
	existing = frappe.db.get_value(
		"Account", {"company": company_doc.name, "account_name": account_name, "is_group": 1}, "name"
	)
	if existing:
		return existing

	root = frappe.db.get_value(
		"Account",
		{
			"company": company_doc.name,
			"root_type": root_type,
			"is_group": 1,
			"parent_account": ["in", ["", None]],
		},
		"name",
	)
	if not root:
		root = frappe.get_all(
			"Account",
			filters={"company": company_doc.name, "root_type": root_type, "is_group": 1},
			order_by="lft asc",
			pluck="name",
			limit=1,
		)
		root = root[0] if root else None
	if not root:
		frappe.throw(_("Company {0} has no root account of type {1}.").format(company_doc.name, root_type))

	group = frappe.get_doc(
		{
			"doctype": "Account",
			"account_name": account_name,
			"company": company_doc.name,
			"parent_account": root,
			"is_group": 1,
			"root_type": root_type,
		}
	)
	group.insert()
	return group.name


def create_account(company_doc, number, info):
	account = frappe.get_doc(
		{
			"doctype": "Account",
			"account_name": info["account_name"],
			"account_number": number,
			"company": company_doc.name,
			"parent_account": get_import_group(company_doc, info["root_type"]),
			"is_group": 0,
			"root_type": info["root_type"],
			"account_currency": company_doc.default_currency,
		}
	)
	account.insert()
	return account.name


def create_party(company_doc, number, info):
	party_type = info["party_type"]
	account = (
		company_doc.default_receivable_account
		if party_type == "Customer"
		else company_doc.default_payable_account
	)
	if not account:
		frappe.throw(
			_("Company {0} has no default {1} account.").format(
				company_doc.name, _("receivable") if party_type == "Customer" else _("payable")
			)
		)

	if frappe.db.exists(party_type, info["party_name"]):
		# customers and suppliers are shared between companies: link the existing one
		doc = frappe.get_doc(party_type, info["party_name"])
		rows = [row for row in doc.accounts if row.company == company_doc.name]
		if not rows:
			doc.append(
				"accounts",
				{"company": company_doc.name, "account": account, "debtor_creditor_number": number},
			)
			doc.save()
			return doc.name
		if not rows[0].debtor_creditor_number:
			rows[0].debtor_creditor_number = number
			doc.save()
			return doc.name
		# it has another number in this company: create a separate party below

	doc = frappe.new_doc(party_type)
	if party_type == "Customer":
		doc.customer_name = info["party_name"]
		doc.customer_type = "Company" if info["is_company"] else "Individual"
		doc.customer_group = frappe.db.get_single_value("Selling Settings", "customer_group") or get_root(
			"Customer Group"
		)
		doc.territory = frappe.db.get_single_value("Selling Settings", "territory") or get_root("Territory")
	else:
		doc.supplier_name = info["party_name"]
		doc.supplier_type = "Company" if info["is_company"] else "Individual"
		doc.supplier_group = frappe.db.get_single_value("Buying Settings", "supplier_group") or get_root(
			"Supplier Group"
		)
	doc.append(
		"accounts", {"company": company_doc.name, "account": account, "debtor_creditor_number": number}
	)
	doc.flags.ignore_mandatory = True
	doc.insert()

	address = info.get("address") or {}
	if address.get("street") and address.get("city"):
		country = get_country(address.get("country")) or company_doc.country
		if country:
			frappe.get_doc(
				{
					"doctype": "Address",
					"address_title": info["party_name"],
					"address_type": "Billing",
					"address_line1": address["street"][:240],
					"city": address["city"][:140],
					"pincode": address.get("pincode"),
					"country": country,
					"is_primary_address": 1,
					"links": [{"link_doctype": party_type, "link_name": doc.name}],
				}
			).insert()

	return doc.name


def get_root(doctype):
	"""A default group for new parties: ERPNext only allows non-group entries."""
	names = frappe.get_all(doctype, filters={"is_group": 0}, order_by="lft asc", pluck="name", limit=1)
	return names[0] if names else None


def get_country(code):
	code = (code or "").strip()
	if not code:
		return None
	return frappe.db.get_value("Country", {"code": code.lower()}, "name")


def make_journal_entry(company_doc, booking, import_name, account_names, parties, cost_centers):
	cost_center = cost_centers.get(booking.cost_center) if booking.cost_center else None
	cost_center = cost_center or company_doc.cost_center

	je = frappe.new_doc("Journal Entry")
	je.company = company_doc.name
	je.posting_date = booking.posting_date
	je.voucher_type = "Opening Entry" if booking.is_opening else "Journal Entry"
	je.is_opening = "Yes" if booking.is_opening else "No"
	if booking.reference:
		je.cheque_no = booking.reference
		je.cheque_date = booking.posting_date
	je.user_remark = " ".join(
		p for p in (booking.remark, _("(DATEV {0} line {1})").format(booking.file_name, booking.line)) if p
	)
	je.datev_import = import_name

	for target, debit, credit in booking.lines:
		row = {
			"debit_in_account_currency": float(debit),
			"credit_in_account_currency": float(credit),
			"cost_center": cost_center,
		}
		if target.party_type:
			party_type, party, party_account = parties.get(target.party_number) or (
				target.party_type,
				target.party,
				None,
			)
			row["party_type"] = party_type
			row["party"] = party
			if target.account_number:
				row["account"] = account_names[target.account_number]
			else:
				row["account"] = party_account or (
					company_doc.default_receivable_account
					if party_type == "Customer"
					else company_doc.default_payable_account
				)
		else:
			row["account"] = account_names[target.account_number]
		je.append("accounts", row)

	je.insert()
	je.submit()
	return je.name


# ---------------------------------------------------------------------------
# Totals in ERPNext (for the comparison report)
# ---------------------------------------------------------------------------


def get_erpnext_totals(company, from_date, to_date):
	"""
	Debit and credit per DATEV key in ERPNext, using the same keys as the import:
	the Debtor/Creditor Number for customer/supplier rows, else the account number.
	"""
	rows = frappe.db.sql(
		"""
		SELECT
			COALESCE(NULLIF(par.debtor_creditor_number, ''), acc.account_number, gl.account) AS datev_key,
			SUM(gl.debit) AS debit,
			SUM(gl.credit) AS credit
		FROM `tabGL Entry` gl
		INNER JOIN `tabAccount` acc ON acc.name = gl.account
		LEFT JOIN `tabParty Account` par
			ON par.parent = gl.party
			AND par.parenttype = gl.party_type
			AND par.company = gl.company
		WHERE gl.company = %(company)s
			AND gl.is_cancelled = 0
			AND gl.posting_date BETWEEN %(from_date)s AND %(to_date)s
		GROUP BY datev_key
		""",
		{"company": company, "from_date": from_date, "to_date": to_date},
		as_dict=True,
	)
	return {
		Planner.clean(r.datev_key) or r.datev_key: (Decimal(str(r.debit)), Decimal(str(r.credit)))
		for r in rows
	}
