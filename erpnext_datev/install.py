import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def after_install():
	make_custom_fields()


def make_custom_fields():
	custom_fields = {
		"Party Account": [
			dict(
				fieldname="debtor_creditor_number",
				label="Debtor/Creditor Number",
				fieldtype="Data",
				insert_after="account",
				translatable=0,
			)
		],
		"Journal Entry": [
			dict(
				fieldname="datev_import",
				label="DATEV Import",
				fieldtype="Link",
				options="DATEV Import",
				insert_after="user_remark",
				read_only=1,
				no_copy=1,
				search_index=1,
			)
		],
	}

	create_custom_fields(custom_fields)
