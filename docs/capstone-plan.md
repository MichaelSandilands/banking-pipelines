# Capstone plan: daily cash and counterparties

## Sources, and how each is loaded

| Source | Arrives as | Load | Watermark | Look-back |
| :--- | :--- | :--- | :--- | :--- |
| ECB reference rates | CSV from the ECB API | `MERGE` on (currency, rate_date) | Start of the last successful run | 3 days: the ECB revises rarely, and late |
| GLEIF LEI records | JSON pages from the GLEIF API | dlt, merged on the LEI | The newest `lastUpdateDate` loaded | 1 day: GLEIF filters by whole days |
| camt.053 statements | XML files in `data/inbox/statements/` | Once per statement id, all entries in one transaction | None: each file is new or already loaded | None |
| Payment events | Webhooks to the receiver | Once per `webhook-id`; status only forward | None: pushed | None |

## Target tables

| Table | Key | Columns |
| :--- | :--- | :--- |
| `statements` | `statement_id` | `sha256`, `account`, `entries`, `loaded_at` |
| `statement_entries` | (`statement_id`, `line`) | `account`, `booking_date`, `amount`, `currency`, `rate_date`, `rate`, `amount_eur`, `counterparty` |

`amount_eur` is `amount / rate`, rounded half to even to the cent, at the ECB rate for the
booking date, or the last working day before it when the ECB published none (weekends and TARGET
closing days). No rate within 7 days: the statement is rejected, not loaded with a guess.

## What stops a statement

* Not safe, well-formed XML, or not valid against `camt.053.001.08.xsd`.
* Opening balance plus entries is not the closing balance.
* No rate for a currency and booking date.
* A statement id already loaded, with different content.

Each goes to `data/quarantine/statements/` with a `.reason.txt` beside it. Nothing is dropped.

## Schema drift worth failing for

* ECB: any column missing, or any new column but `ACTION` (Lab 13).
* GLEIF: a changed type; new columns are allowed and counted (Lab 14).
* Statements: anything the XSD refuses.
