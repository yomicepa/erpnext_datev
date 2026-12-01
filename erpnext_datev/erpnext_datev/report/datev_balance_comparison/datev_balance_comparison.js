// Copyright (c) 2026, ALYF GmbH and contributors
// For license information, please see license.txt

frappe.query_reports["DATEV Balance Comparison"] = {
	filters: [
		{
			fieldname: "datev_import",
			label: __("DATEV Import"),
			fieldtype: "Link",
			options: "DATEV Import",
			reqd: 1,
		},
		{
			fieldname: "only_differences",
			label: __("Only Differences"),
			fieldtype: "Check",
		},
	],

	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (column.fieldname === "difference" && data && Math.abs(data.difference || 0) >= 0.005) {
			value = `<span style="color: var(--red-500); font-weight: bold">${value}</span>`;
		}
		return value;
	},
};
