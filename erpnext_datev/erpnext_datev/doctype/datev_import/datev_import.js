// Copyright (c) 2026, ALYF GmbH and contributors
// For license information, please see license.txt

frappe.ui.form.on("DATEV Import", {
	onload(frm) {
		frappe.realtime.on("datev_import_done", (data) => {
			if (data.name === frm.doc.name) {
				frm.reload_doc();
			}
		});
	},

	refresh(frm) {
		frm.fields_dict.preview_html.$wrapper.html(frm.doc.preview || "");
		set_intro(frm);

		if (frm.is_new()) {
			return;
		}

		if (["Draft", "Checked"].includes(frm.doc.status) && !frm.is_dirty()) {
			frm.add_custom_button(__("Check File"), () => call(frm, "check_file"));
		}

		if (frm.doc.status === "Checked" && !frm.is_dirty()) {
			frm.add_custom_button(__("Start Import"), () => {
				frappe.confirm(
					__(
						"Create {0} Journal Entries, {1} accounts and {2} customers/suppliers in company {3}?",
						[frm.doc.bookings, frm.doc.new_accounts, frm.doc.new_parties, frm.doc.company]
					),
					() => call(frm, "start_import")
				);
			}).addClass("btn-primary");
		}

		if (frm.doc.status === "Queued") {
			frm.add_custom_button(__("Reset"), () => {
				frappe.confirm(
					__(
						"Use this only if the background job stopped without finishing (for example after a server restart). Reset the status?"
					),
					() => call(frm, "reset_queued")
				);
			});
		}

		if (frm.doc.status === "Imported") {
			frm.add_custom_button(__("Balance Comparison"), () => {
				frappe.set_route("query-report", "DATEV Balance Comparison", {
					datev_import: frm.doc.name,
				});
			});
			frm.add_custom_button(__("Journal Entries"), () => {
				frappe.set_route("List", "Journal Entry", { datev_import: frm.doc.name });
			});
			frm.add_custom_button(__("Undo Import"), () => {
				frappe.confirm(
					__(
						"Cancel all {0} Journal Entries of this import? Accounts and customers/suppliers that were created stay.",
						[frm.doc.journal_entries]
					),
					() => call(frm, "undo_import")
				);
			});
		}
	},
});

function call(frm, method) {
	frappe.call({
		doc: frm.doc,
		method: method,
		freeze: true,
		freeze_message: __("Please wait ..."),
		callback: () => frm.reload_doc(),
	});
}

function set_intro(frm) {
	const messages = {
		Draft: __("Attach the DATEV file, save, then click Check File."),
		Checked: __("The file has no errors. Review the preview, then click Start Import."),
		Queued: __("The import is running in the background. This page updates when it is done."),
		Imported: __(
			"Imported. Use Balance Comparison to compare every account with the DATEV totals."
		),
		Failed: __("The import failed. Nothing was imported. See the Errors section."),
		Undone: __("The Journal Entries of this import were cancelled."),
	};
	const colors = { Checked: "green", Imported: "green", Failed: "red", Queued: "blue" };
	frm.set_intro(messages[frm.doc.status] || "", colors[frm.doc.status] || "blue");
}
