"""
Compare the totals per DATEV account in an imported file with the ledger in ERPNext.

The DATEV side comes from the file (saved when the file was checked). The
ERPNext side comes from the GL Entries of the company in the same period.
Customer/supplier rows are counted under their Debtor/Creditor Number, like
the personal accounts in DATEV. If every difference is zero, nothing is
missing and nothing was added.
"""

from decimal import Decimal

import frappe
from frappe import _

from erpnext_datev.utils.datev_import import Planner, get_erpnext_totals


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.datev_import:
		return get_columns(), [], None

	doc = frappe.get_doc("DATEV Import", filters.datev_import)
	doc.check_permission("read")
	if not (doc.period_from and doc.period_to):
		frappe.throw(_("Check the file of {0} first.").format(doc.name))

	currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	datev = {row.datev_account: (Decimal(str(row.debit)), Decimal(str(row.credit))) for row in doc.totals}
	erpnext = get_erpnext_totals(doc.company, doc.period_from, doc.period_to)
	names = get_names(doc.company)

	data = []
	differences = 0
	for key in sorted(set(datev) | set(erpnext), key=lambda k: (len(k), k)):
		d_debit, d_credit = datev.get(key, (Decimal(0), Decimal(0)))
		e_debit, e_credit = erpnext.get(key, (Decimal(0), Decimal(0)))
		difference = (e_debit - e_credit) - (d_debit - d_credit)
		if difference:
			differences += 1
		if filters.only_differences and not difference:
			continue
		data.append(
			{
				"datev_account": key,
				"account_name": names.get(key, ""),
				"datev_debit": float(d_debit),
				"datev_credit": float(d_credit),
				"datev_balance": float(d_debit - d_credit),
				"erpnext_debit": float(e_debit),
				"erpnext_credit": float(e_credit),
				"erpnext_balance": float(e_debit - e_credit),
				"difference": float(difference),
				"currency": currency,
			}
		)

	if differences:
		message = _(
			"{0} accounts differ. Tick 'Only Differences' to list them, then check their bookings in the General Ledger."
		).format(differences)
		indicator = "red"
	else:
		message = _("All accounts match: ERPNext has the same totals as the DATEV file ({0} to {1}).").format(
			frappe.utils.formatdate(doc.period_from), frappe.utils.formatdate(doc.period_to)
		)
		indicator = "green"

	report_summary = [
		{"value": len(set(datev) | set(erpnext)), "label": _("Accounts"), "datatype": "Int"},
		{"value": differences, "label": _("Differences"), "datatype": "Int", "indicator": indicator},
	]
	return get_columns(), data, f"<p>{message}</p>", None, report_summary


def get_names(company):
	names = {}
	for acc in frappe.get_all(
		"Account",
		filters={"company": company, "account_number": ["is", "set"]},
		fields=["account_number", "account_name"],
	):
		names[Planner.clean(acc.account_number)] = acc.account_name
	for party_type in ("Customer", "Supplier"):
		for row in frappe.get_all(
			"Party Account",
			filters={"parenttype": party_type, "company": company, "debtor_creditor_number": ["is", "set"]},
			fields=["parent", "debtor_creditor_number"],
		):
			names[Planner.clean(row.debtor_creditor_number)] = f"{_(party_type)}: {row.parent}"
	return names


def get_columns():
	money = {"fieldtype": "Currency", "options": "currency", "width": 120}
	return [
		{"label": _("DATEV Account"), "fieldname": "datev_account", "fieldtype": "Data", "width": 110},
		{"label": _("Name"), "fieldname": "account_name", "fieldtype": "Data", "width": 220},
		{"label": _("DATEV Debit"), "fieldname": "datev_debit", **money},
		{"label": _("DATEV Credit"), "fieldname": "datev_credit", **money},
		{"label": _("DATEV Balance"), "fieldname": "datev_balance", **money},
		{"label": _("ERPNext Debit"), "fieldname": "erpnext_debit", **money},
		{"label": _("ERPNext Credit"), "fieldname": "erpnext_credit", **money},
		{"label": _("ERPNext Balance"), "fieldname": "erpnext_balance", **money},
		{"label": _("Difference"), "fieldname": "difference", **money},
		{
			"label": _("Currency"),
			"fieldname": "currency",
			"fieldtype": "Link",
			"options": "Currency",
			"hidden": 1,
		},
	]
