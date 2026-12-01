from erpnext_datev.install import make_custom_fields


def execute():
	"""Add the field "DATEV Import" to Journal Entry on existing sites."""
	make_custom_fields()
