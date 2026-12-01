// Copyright (c) 2026, ALYF GmbH and contributors
// For license information, please see license.txt

frappe.listview_settings["DATEV Import"] = {
	get_indicator(doc) {
		const colors = {
			Draft: "gray",
			Checked: "blue",
			Queued: "orange",
			Imported: "green",
			Failed: "red",
			Undone: "gray",
		};
		return [__(doc.status), colors[doc.status] || "gray", "status,=," + doc.status];
	},
};
