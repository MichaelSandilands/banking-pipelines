# Capstone plan: daily cash and counterparties

## Sources, and how each is loaded

| Source | Arrives as | Load | Watermark | Look-back |
| :--- | :--- | :--- | :--- | :--- |
| ECB reference rates | CSV from the ECB API, landed | Each landed file once, oldest first: `MERGE` on (currency, rate_date) | When the last successful extract sent its request | 3 days: the ECB revises rarely, and late |
| GLEIF LEI records | JSON pages from the GLEIF API, landed | dlt, merged on the LEI, then checked and published | When the last successful extract sent its request | 1 day: GLEIF filters by whole days |
| camt.053 statements | XML files in `data/inbox/statements/`, landed | Once per statement, each with its entries in one transaction | None: each landed file is loaded once | None |
| Payment events | Webhooks to the receiver | Once per `webhook-id`; status only forward | None: pushed | None |

## Target tables

| Table | Key | Columns |
| :--- | :--- | :--- |
| `statements` | `statement_id` | `sha256` (the file's), `account`, `entries`, `loaded_at`, `statement_sha256`, `file` (the landed file) |
| `statement_entries` | (`statement_id`, `line`) | `account`, `booking_date`, `amount`, `currency`, `rate_date`, `rate`, `amount_eur`, `counterparty` |

`amount_eur` is `amount / rate`, rounded half to even to the cent, at the ECB rate for the
booking date, or the last working day before it when the ECB published none (weekends and TARGET
closing days). No rate within 7 days: the statement is rejected, not loaded with a guess.

## What stops a statement

* Not safe, well-formed XML, or not valid against `camt.053.001.08.xsd`.
* Opening balance (`OPBD`, or `PRCD` when there is no `OPBD`) plus entries is not the closing
  balance (`CLBD`).
* No rate for a currency and booking date.
* A statement id already loaded, with different content.

A file with any such statement is copied to `data/quarantine/statements/`, with a `.reason.txt`
beside it naming each refused statement; its other statements still load. The landed original
stays as it was. Nothing is dropped.

## Schema drift worth failing for

* ECB: any column missing, or any new column but `ACTION` (Lab 13).
* GLEIF: a changed type in a top-level column stops the raw load (Lab 14). Records are kept as
  JSON, so drift inside a record is caught by `publish-gleif`'s checks, which leave the
  published tables untouched.
* Statements: anything the XSD refuses.
