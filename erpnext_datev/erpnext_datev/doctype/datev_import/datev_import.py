# Copyright (c) 2026, ALYF GmbH and contributors
# For license information, please see license.txt

import hashlib
import traceback

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import escape_html, fmt_money

from erpnext_datev.utils.datev_import import Planner, build_plan, execute_plan

EDITABLE = ("Draft", "Checked")
SHOW_ROWS = 50


class DATEVImport(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from erpnext_datev.erpnext_datev.doctype.datev_import_total.datev_import_total import DATEVImportTotal

		account_length: DF.Int
		bookings: DF.Int
		chart_of_accounts: DF.Data | None
		client_number: DF.Data | None
		company: DF.Link
		consultant_number: DF.Data | None
		create_missing_accounts: DF.Check
		create_missing_parties: DF.Check
		errors: DF.Code | None
		file_hash: DF.Data | None
		fiscal_year_start: DF.Date | None
		format_type: DF.Data | None
		import_file: DF.Attach
		journal_entries: DF.Int
		new_accounts: DF.Int
		new_parties: DF.Int
		period_from: DF.Date | None
		period_to: DF.Date | None
		preview: DF.LongText | None
		status: DF.Literal["Draft", "Checked", "Queued", "Imported", "Failed", "Undone"]
		total_credit: DF.Currency
		total_debit: DF.Currency
		totals: DF.Table[DATEVImportTotal]
	# end: auto-generated types

	def validate(self):
		if self.status not in EDITABLE or not self.import_file:
			# without a file, Frappe's mandatory check shows the right message
			return

		file_hash = hashlib.sha256(self.get_file_content()).hexdigest()
		if (self.file_hash and self.file_hash != file_hash) or self.has_value_changed("company"):
			# a different file or company: the last check is no longer valid
			self.reset_result()
		self.file_hash = file_hash
		self.check_duplicate()

	def on_trash(self):
		if self.status == "Imported":
			frappe.throw(_("Undo the import before deleting it."))
		if self.status == "Queued":
			frappe.throw(_("The import is running. If it is stuck, use Reset first."))

	def get_file_content(self) -> bytes:
		file_doc = frappe.get_doc("File", {"file_url": self.import_file})
		return read_file(file_doc)

	def get_file_name(self) -> str:
		"""The name the user uploaded. The URL can be an S3 link with a query string."""
		name = frappe.db.get_value("File", {"file_url": self.import_file}, "file_name")
		return name or (self.import_file or "").split("?", 1)[0].rsplit("/", 1)[-1]

	def check_duplicate(self):
		other = frappe.db.get_value(
			"DATEV Import",
			{
				"company": self.company,
				"file_hash": self.file_hash,
				"status": ["in", ["Checked", "Queued", "Imported"]],
				"name": ["!=", self.name],
			},
			["name", "status"],
			as_dict=True,
		)
		if other:
			frappe.throw(
				_(
					"This file is already in {0} ({1}) for company {2}. The same file cannot be imported twice."
				).format(
					frappe.utils.get_link_to_form("DATEV Import", other.name), _(other.status), self.company
				),
				title=_("Duplicate File"),
			)

	def reset_result(self):
		self.status = "Draft"
		for field in (
			"format_type",
			"consultant_number",
			"client_number",
			"chart_of_accounts",
			"fiscal_year_start",
			"period_from",
			"period_to",
			"account_length",
			"bookings",
			"new_accounts",
			"new_parties",
			"total_debit",
			"total_credit",
			"journal_entries",
			"preview",
			"errors",
		):
			self.set(field, None)
		self.set("totals", [])

	def make_plan(self):
		return build_plan(
			self.company,
			self.get_file_name(),
			self.get_file_content(),
			create_accounts=self.create_missing_accounts,
			create_parties=self.create_missing_parties,
		)

	@frappe.whitelist()
	def check_file(self):
		"""Read the file and show what the import would do. Writes nothing else."""
		self.check_permission("write")
		if self.status not in EDITABLE:
			frappe.throw(_("Only a draft import can be checked."))

		plan = self.make_plan()
		self.reset_result()
		check_overlap(plan, self.company, self.name)

		header = plan.header
		if header:
			self.format_type = header.format_type
			self.consultant_number = header.consultant_number
			self.client_number = header.client_number
			self.chart_of_accounts = f"SKR{plan.skr}" if plan.skr else ""
			self.fiscal_year_start = header.fiscal_year_start
			self.account_length = header.account_length
		self.period_from = plan.period_from
		self.period_to = plan.period_to

		self.bookings = len(plan.bookings)
		self.new_accounts = len(plan.new_accounts)
		self.new_parties = len(plan.new_parties)
		self.total_debit = float(sum(v[0] for v in plan.totals.values()))
		self.total_credit = float(sum(v[1] for v in plan.totals.values()))
		for key, (debit, credit) in sorted(plan_totals(plan).items(), key=lambda kv: (len(kv[0]), kv[0])):
			self.append("totals", {"datev_account": key, "debit": debit, "credit": credit})

		self.errors = "\n".join(plan.errors)
		self.preview = self.make_preview(plan)
		self.status = "Draft" if plan.errors or not plan.bookings else "Checked"
		if not plan.errors and not plan.bookings:
			self.errors = _("The file contains no bookings.")
		self.save()
		return self.status

	def make_preview(self, plan) -> str:
		currency = frappe.get_cached_value("Company", self.company, "default_currency")
		parts = []

		if plan.errors:
			parts.append(
				'<p class="text-danger"><b>{}</b></p>'.format(
					_(
						"{0} errors: nothing can be imported until they are fixed. See the Errors section."
					).format(len(plan.errors))
				)
			)
		else:
			parts.append(
				'<p class="text-success"><b>{}</b></p>'.format(
					_("The file is ready: {0} bookings, debit {1} = credit {2}.").format(
						len(plan.bookings),
						fmt_money(self.total_debit, currency=currency),
						fmt_money(self.total_credit, currency=currency),
					)
				)
			)

		if plan.new_accounts:
			rows = "".join(
				"<tr><td>{}</td><td>{}</td><td>{}</td></tr>".format(
					escape_html(number), escape_html(info["account_name"]), _(info["root_type"])
				)
				for number, info in sorted(plan.new_accounts.items())[:SHOW_ROWS]
			)
			parts.append(
				"<h5>{}</h5>".format(_("Accounts to create ({0})").format(len(plan.new_accounts)))
				+ "<p class='text-muted small'>{}</p>".format(
					_(
						"They are created under the group 'DATEV Import (...)' of their type. Check the type; to use another parent, create the account yourself before the import."
					)
				)
				+ '<table class="table table-bordered table-sm"><tr><th>{}</th><th>{}</th><th>{}</th></tr>{}</table>'.format(
					_("Number"), _("Name"), _("Type"), rows
				)
				+ self.more(len(plan.new_accounts))
			)

		if plan.new_parties:
			rows = "".join(
				"<tr><td>{}</td><td>{}</td><td>{}</td></tr>".format(
					escape_html(number), _(info["party_type"]), escape_html(info["party_name"])
				)
				for number, info in sorted(plan.new_parties.items())[:SHOW_ROWS]
			)
			parts.append(
				"<h5>{}</h5>".format(_("Customers / Suppliers to create ({0})").format(len(plan.new_parties)))
				+ '<table class="table table-bordered table-sm"><tr><th>{}</th><th>{}</th><th>{}</th></tr>{}</table>'.format(
					_("Number"), _("Type"), _("Name"), rows
				)
				+ self.more(len(plan.new_parties))
			)

		if plan.warnings:
			parts.append(
				"<h5>{}</h5><ul>{}</ul>".format(
					_("Warnings ({0})").format(len(plan.warnings)),
					"".join(f"<li>{escape_html(w)}</li>" for w in plan.warnings[:SHOW_ROWS]),
				)
				+ self.more(len(plan.warnings))
			)

		return "".join(parts)

	@staticmethod
	def more(count):
		if count <= SHOW_ROWS:
			return ""
		return "<p class='text-muted'>{}</p>".format(_("... and {0} more.").format(count - SHOW_ROWS))

	@frappe.whitelist()
	def start_import(self):
		self.check_permission("write")
		if self.status != "Checked":
			frappe.throw(_("Check the file first. Only a checked file without errors can be imported."))

		self.status = "Queued"
		self.save()
		self.enqueue(run_import)
		return self.status

	@frappe.whitelist()
	def undo_import(self):
		self.check_permission("write")
		if self.status != "Imported":
			frappe.throw(_("Only an imported file can be undone."))

		self.status = "Queued"
		self.save()
		self.enqueue(run_undo)
		return self.status

	def enqueue(self, method):
		frappe.enqueue(
			method,
			queue="long",
			timeout=4 * 3600,
			job_id=get_job_id(self.name),
			deduplicate=True,
			import_name=self.name,
			now=frappe.flags.in_test,
			enqueue_after_commit=True,
		)

	@frappe.whitelist()
	def reset_queued(self):
		"""
		Recover from a background job that stopped without finishing
		(worker restart, timeout). Its changes were rolled back by the database.
		"""
		self.check_permission("write")
		if self.status != "Queued":
			frappe.throw(_("Only a queued import can be reset."))
		if is_job_enqueued(get_job_id(self.name)):
			frappe.throw(_("The background job is still queued or running. Wait until it is done."))

		count = frappe.db.count("Journal Entry", {"datev_import": self.name, "docstatus": 1})
		self.db_set(
			{
				"status": "Imported" if count else "Failed",
				"journal_entries": count,
				"errors": _(
					"The background job stopped without finishing. Its changes were rolled back. Status was reset."
				),
			}
		)
		return self.status


def read_file(file_doc) -> bytes:
	"""
	Bytes of an attached file, also when the site stores attachments in S3
	(app frappe_s3_attachment): then the file is not on the local disk.
	"""
	key = file_doc.get("s3_object_key")
	if key:
		return read_from_s3(key, file_doc.get("s3_container"))
	content = file_doc.get_content()
	return content.encode("utf-8") if isinstance(content, str) else content


def read_from_s3(key, container=None) -> bytes:
	if "frappe_s3_attachment" not in frappe.get_installed_apps():
		frappe.throw(_("The file is stored in S3, but the S3 attachment app is not installed."))

	from frappe_s3_attachment.controller import S3Operations

	return S3Operations().read_file_from_s3(key, container=container)["Body"].read()


def get_job_id(import_name):
	return f"datev_import::{import_name}"


def is_job_enqueued(job_id):
	from frappe.utils.background_jobs import is_job_enqueued as enqueued

	return enqueued(job_id)


def plan_totals(plan) -> dict:
	"""{DATEV account: (debit, credit)} rounded to cents, as stored in the totals table."""
	return {
		Planner.clean(key): (round(float(debit), 2), round(float(credit), 2))
		for key, (debit, credit) in plan.totals.items()
	}


def check_overlap(plan, company, import_name):
	"""
	Block a second import of the same period. A new DATEV export of the same
	year is a different file (new timestamp), so the file hash alone does not
	find it.
	"""
	if not (plan.period_from and plan.period_to):
		return
	other = frappe.db.get_value(
		"DATEV Import",
		{
			"company": company,
			"status": ["in", ["Queued", "Imported"]],
			"name": ["!=", import_name],
			"period_from": ["<=", plan.period_to],
			"period_to": [">=", plan.period_from],
		},
		["name", "period_from", "period_to"],
		as_dict=True,
	)
	if other:
		plan.error(
			_(
				"Bookings from {0} to {1} were already imported by {2}, and this file overlaps that period. Undo {2} first, or remove the overlapping bookings from the file."
			).format(
				frappe.utils.formatdate(other.period_from),
				frappe.utils.formatdate(other.period_to),
				other.name,
			)
		)


def run_import(import_name):
	doc = frappe.get_doc("DATEV Import", import_name)
	frappe.db.savepoint("datev_import")
	try:
		plan = doc.make_plan()
		check_overlap(plan, doc.company, doc.name)
		if plan.errors:
			frappe.throw("\n".join(plan.errors))
		checked = {row.datev_account: (round(row.debit, 2), round(row.credit, 2)) for row in doc.totals}
		if plan_totals(plan) != checked or len(plan.bookings) != doc.bookings:
			frappe.throw(
				_(
					"The file or the DATEV Settings changed after Check File, so the result would differ from the preview. Check the file again."
				)
			)
		count = execute_plan(plan, doc.company, doc.name)
	except Exception:
		frappe.db.rollback(save_point="datev_import")
		doc.db_set(
			{
				"status": "Failed",
				"journal_entries": 0,
				"errors": _("Nothing was imported. Error:") + "\n" + traceback.format_exc(),
			}
		)
	else:
		doc.db_set({"status": "Imported", "journal_entries": count})

	if not frappe.flags.in_test:
		frappe.db.commit()
	notify(doc)


def run_undo(import_name):
	doc = frappe.get_doc("DATEV Import", import_name)
	frappe.db.savepoint("datev_undo")
	try:
		entries = frappe.get_all(
			"Journal Entry",
			filters={"datev_import": import_name, "docstatus": 1},
			order_by="creation desc",
			pluck="name",
		)
		for name in entries:
			frappe.get_doc("Journal Entry", name).cancel()
	except Exception:
		frappe.db.rollback(save_point="datev_undo")
		doc.db_set(
			{
				"status": "Imported",
				"errors": _("Undo failed, nothing was changed. Error:") + "\n" + traceback.format_exc(),
			}
		)
	else:
		doc.db_set({"status": "Undone", "errors": ""})

	if not frappe.flags.in_test:
		frappe.db.commit()
	notify(doc)


def notify(doc):
	frappe.publish_realtime("datev_import_done", {"name": doc.name}, doctype=doc.doctype, docname=doc.name)
