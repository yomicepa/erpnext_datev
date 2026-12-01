# Copyright (c) 2026, ALYF GmbH and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class DATEVTaxRule(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		description: DF.Data | None
		key: DF.Data
		parent: DF.Data
		parentfield: DF.Data
		parenttype: DF.Data
		rate: DF.Percent
		rule_type: DF.Literal["Tax Code", "Automatic Account"]
		tax_account: DF.Link | None
		vat_side: DF.Literal["", "Output VAT", "Input VAT"]
	# end: auto-generated types

	pass
