## ERPNext - DATEV Integration

Integration between [ERPNext](https://github.com/frappe/erpnext) and DATEV.

- [DATEV Unternehmen Online](https://www.datev.de/web/de/mydatev/online-anwendungen/datev-unternehmen-online/)

    When a voucher is submitted, it will be sent to DATEV Unternehmen Online by email. Either by converting the document to PDF first (outgoing vouchers) or by sending files attached to the document (incoming vouchers).

- DATEV CSV Export

    Export raw **GL Entries** from ERPNext in the DATEV CSV format.

- DATEV Import

    Import bookings, account names and customers/suppliers from DATEV files (for example the export of a tax consultant), one fiscal year at a time, and compare every account with the DATEV totals.

## Install on Frappe Cloud

1. Go to https://frappecloud.com/dashboard/#/sites and click the "New Site" button.
2. In Step 2 ("Select apps to install"), select "ERPNext" and "DATEV Unternehmen Online Integration".
3. Complete the new site wizard.


## Setup DATEV CSV Export

1. Datev Settings

    Configure you client number, you tax consultant's number and a temporary against account. We recommend keeping the default against account "9090" as described in the [DATEV Help Center](https://apps.datev.de/help-center/documents/1002764).

2. DATEV Report

    Now you can use the report "DATEV". This is a preview of the transactions data. It can be exported, along with the master data, as zip file via the report's menu. Your tax xonsultant can then import your GL Entries into his DATEV system.

3. What is exported

    - Only GL Entries that are not cancelled. A cancelled voucher and its reverse rows are left out, so the export matches the ledger reports.
    - Customers and Suppliers that have a **Debtor/Creditor Number** for the exported company (in the _Accounts_ table of the party). Parties of other companies are not exported. The report shows a warning for parties that have bookings in the period but no number.
    - The party's primary address. If there is none, another address is used. Parties without an address are exported without address fields.
    - The due date ("Fälligkeit") only if _Exclude Due Date_ is unchecked in **DATEV Settings** (checked by default). This export does not use DATEV personal accounts (OPOS), so DATEV warns about every row with a due date.

> [!IMPORTANT]
> If a voucher was already imported into DATEV and is cancelled later in ERPNext, the next export does **not** contain a reversal: the original rows are dated in the old period and cancelled rows are skipped. Enable _Enable Immutable Ledger_ in **Accounts Settings**, so that a cancellation posts reverse entries on the cancellation date, which are exported with the next period. Alternatively, do not cancel; post a reversing **Journal Entry** instead.

> [!IMPORTANT]
> ERPNext does not have automatic VAT deduction ("Automatikkonten") on the GL Entry level. By using the default against account "9090", the automation is disabled.
> 
> If you use a different against account, please ensure to only book to non-automatic accounts in ERPNext. Otherwise, the VAT deduction will be incorrect.

## DATEV Import

Use it to check the bookings of a tax consultant in ERPNext, or to move DATEV data to ERPNext.

1. Ask the tax consultant for a DATEV export of **one fiscal year**: bookings (Buchungsstapel), account names (Kontenbeschriftungen) and customers/suppliers (Debitoren/Kreditoren), as a zip file or single CSV files.
2. In ERPNext, create the **Fiscal Year** and the **DATEV Settings** of the company. The consultant and client ID in the file must match the settings.
3. Open **DATEV Import**, select the company, attach the file and save.
4. Click **Check File**. Nothing is written yet. The preview shows the period, the number of bookings, the accounts and customers/suppliers that will be created, and all errors. Errors block the import.
5. Click **Start Import**. It runs in the background. Either everything is imported or nothing (on any error, all changes are rolled back).
6. Open **Balance Comparison**: every DATEV account with the DATEV totals next to the ERPNext totals. If all differences are zero, nothing is missing.
7. **Undo Import** cancels all Journal Entries of the import. Created accounts and customers/suppliers stay.

How the data is imported:

- Every DATEV line becomes one **Journal Entry** with the same date, amount, document number (as reference) and text. The DATEV file and line number are in the remark, and the field _DATEV Import_ links it to the import.
- **Each file describes itself.** The fiscal year start, period, account length and chart (SKR03/SKR04) are read from the first line of the file, so each year is imported with its own settings. Dates without a year (TTMM) get the year from the file header.
- **Accounts** are matched by the ERPNext _Account Number_ of the company. Missing accounts are created under a group "DATEV Import (Asset / Liability / ...)"; the type is derived from the SKR03/SKR04 number range. For other charts, create the accounts before the import.
- **Customers/suppliers**: DATEV personal accounts (account length + 1 digits, for example 10000-69999 customers and 70000-99999 suppliers with length 4) are matched by the _Debtor/Creditor Number_ in the _Accounts_ table of the party. Missing ones are created from the Debitoren/Kreditoren file, with their address. An existing party with the same name is linked to the company instead of creating a second one.
- **Opening balances** (against accounts 9000-9009 or the _Opening Against Account Number_) become opening entries.
- **VAT**: DATEV calculates VAT automatically for tax codes (BU-Schlüssel) and automatic accounts (for example 4400 "Erlöse 19 % USt"). The import splits these gross amounts into net amount and VAT. The tax codes 2, 3, 8, 9 and 401 and the automatic accounts of SKR03/SKR04 (from the DATEV charts) are built in; add or change rules in **DATEV Settings > Import: VAT Rules**. A tax code or automatic account with an unknown rate blocks the import instead of guessing. Code 40 turns the automatic off, and bookings against the _Temporary Against Account Number_ (9090) have no automatic, like in DATEV.
- Reversals (Generalumkehr) are booked on the opposite side.
- Amounts in a foreign currency need the column _Basis-Umsatz_ in the company currency.
- A zip may contain several booking files (for example one batch per month); each line is read with the header of its own file.
- **No double import**: the same file, or any file whose period overlaps an import that is already done, is blocked (undo the first import to replace it). A new export of the same year counts as overlapping, even though the file is different.
- The import posts exactly what Check File showed: if the file or the DATEV Settings change in between, the import stops and asks for a new check.
- With a tax code, the VAT is booked on the revenue/expense account, not on the customer/supplier or bank/cash account (if both are revenue/expense accounts, on the Gegenkonto, like DATEV).
- If the server stops during an import (restart, timeout), the database rolls everything back and the import stays "Queued". Use **Reset** to set it to Failed (or Imported for a stopped undo).

> [!NOTE]
> Bookings with special tax keys (for example reverse charge, EU deliveries, partial input VAT) need a VAT rule before they can be imported. Check the first import of real data with the **Balance Comparison** against the tax consultant's trial balance (Summen- und Saldenliste).

## Setup DATEV Unternehmen Online [en]

1. Open **DATEV Unternehmen Online Settings**
2. Enable the integration
3. Select the _Email Account_ that should be used to send receipts to DATEV Unternehmen Online
4. Add a row to the table
5. Select the _Voucher Type_ (**Sales Invoice**, **Purchase Invoice** or **Expense Claim**)
6. Paste the target email address provided by DATEV Unternehmen Online ([DATEV Help Center](https://apps.datev.de/help-center/documents/1007550))
8. Enable "Add Attachments" or "Add Print"
9. Save

![datev-unternehmen-online-settings](https://user-images.githubusercontent.com/14891507/155744820-f7eb3aa7-ba36-4a66-aa12-80e75fc467de.png)

## Einrichtung DATEV Unternehmen Online [de]

1. Öffnen Sie **DATEV Unternehmen Online-Einstellungen** (engl. **DATEV Unternehmen Online Settings**)
2. Aktivieren Sie die Integration
3. Wählen Sie das _E-Mail-Konto_ (engl. _Email Account_) aus, das für den Versand von Belegen an DATEV Unternehmen Online verwendet werden soll
4. Fügen Sie der Tabelle eine Zeile hinzu
5. Wählen Sie die _Belegart_ (engl. _Voucher Type_)
6. Fügen Sie die für diese Belegart von DATEV Unternehmen Online bereitgestellte Ziel-E-Mail-Adresse ein (mehr dazu im [DATEV Help Center](https://apps.datev.de/help-center/documents/1007550))
    > **Achtung:** Die E-Mail-Adresse des Senders muss mit dem in Schritt 3 ausgewählten E-Mail-Konto übereinstimmen
8. Aktivieren Sie "Anhänge hinzufügen" oder "Druck hinzufügen".
9. Speichern Sie die **DATEV Unternehmen Online-Einstellungen**

## Kompatibilität mit _PDF on Submit_

Falls Sie [PDF on Submit](https://github.com/alyf-de/erpnext_pdf-on-submit) für dieselbe Belegart verwenden, wählen Sie "Anhänge hinzufügen" statt "Druck hinzufügen". _PDF on Submit_ fügt dann die PDF-Datei als Anhang zum Beleg hinzu und die DATEV-Integration versendet diesen.

## Disclaimer

"DATEV" and "DATEV Unternehmen Online" are trademarks of [DATEV eG](https://www.datev.de/). This integration is not approved or endorsed by DATEV eG.

## License

GPLv3
