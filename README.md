# banking-pipelines

[![CI](https://github.com/MichaelSandilands/banking-pipelines/actions/workflows/ci.yml/badge.svg)](https://github.com/MichaelSandilands/banking-pipelines/actions/workflows/ci.yml)

A daily "cash and counterparties" pipeline of the kind a bank's data engineering team runs:
exchange rates, counterparty records, bank statements and payment events. Each is landed as
received, loaded once, checked, and recorded. Typed, tested to 100% coverage, linted, and run by
Apache Airflow.

## What it does

| Step | Source | What happens |
| :--- | :--- | :--- |
| Rates | ECB Data Portal | Changes since the last extract, with a 3-day look-back, landed, then merged idempotently; schema drift stops the step; two rows for one day are quarantined |
| Counterparties | GLEIF API | Records changed since the last extract, with a 1-day look-back, paged by cursor, landed page by page and reconciled against GLEIF's total; loaded raw with dlt, merged on the LEI; checked, then published as typed tables |
| Statements | ISO 20022 camt.053 files | Landed and removed from the inbox; each statement validated against the XSD, its control totals checked, converted to EUR at the day's rate (half to even), loaded once |
| Payment events | Webhooks | Signatures checked (Standard Webhooks), stale timestamps refused, each `webhook-id` recorded once, a payment's status only moved forward |
| Outputs | DuckDB | The day's statement entries as Parquet with an explicit schema, the day's rates as CSV |

Every step that extracts or loads data writes a row to `run_log` with its status and counts. Bad
input is never dropped: either it is quarantined in `data/quarantine/` with its reason and the
step exits 3, or the step stops with exit 1, changes nothing consumers read, and the input stays
in landing (or raw) for the fix.

## How data flows

    extract ──► landing ──► raw ──► checked ──► published ──► outputs

1. **Landing** (`data/landing/<source>/`): every answer and file exactly as received, named by
   when it arrived, never by business date:
   `<source>/<YYYY-MM-DD>/<received_at>_<run_id>[_<part>].<ext>`. Files are read-only and never
   replaced. A corrected file for the same day lands beside the first. Each source has a
   `manifest.jsonl`: run id, request (URL and parameters, never secrets), received time, HTTP
   status, `Content-Type`, `Last-Modified`, size and SHA-256. Nothing is parsed before it lands,
   and every parser re-checks the checksum first.
2. **Raw**: what landed, loaded as it is.
   * ECB: `raw_ecb.rate_changes`, every row of every applied file, appended.
   * GLEIF: `raw_gleif.lei_records`, one row per LEI, merged on it, with `attributes`,
     `relationships` and `links` as JSON columns, and where each row came from:
     `_golden_copy_publish_date`, `_extracted_at`, `_run_id`, `_landed_file`.
3. **Checked**, before anything consumers read changes.
   * ECB: columns as expected, at most one row per currency and day.
   * GLEIF: distinct records received reach GLEIF's total, then on staging tables: one row per
     LEI, the id is the LEI, LEI check digits, a legal name, a readable last update, BICs that
     look like BICs, and no fewer records than already published.
   * Statements: safe XML, valid against the XSD, opening (`OPBD`, or `PRCD`) plus entries equals
     closing (`CLBD`), a rate for every currency.
4. **Published**: `ecb_rates` (merged), `gleif.lei_entities` and `gleif.lei_bics` (replaced from
   staging in one transaction, only if every check passes), `statements` and `statement_entries`
   (each statement in its own transaction).
5. **Outputs**: `data/outputs/statement_entries_<day>.parquet` and
   `data/exports/ecb_rates_<day>.csv`.

`processed_files` records each landed file once it has been applied or quarantined, so a file is
never applied twice, and a crash between landing and loading is picked up by the next run.

An extract's watermark is the moment its request was sent, kept in `run_log` and set only when
the extract succeeds. The next extract asks for changes since then, less the look-back. Applying
files never moves it.

## Run it offline

    uv sync --locked
    mkdir -p data/inbox/statements && cp tests/samples/camt053_*.xml data/inbox/statements/
    uv run banking-pipelines apply-rate-changes tests/fixtures/ecb/ecb_exr_2026-11-02_2026-12-11.csv
    uv run banking-pipelines run-daily --date 2026-12-12   # loads two statements, quarantines one: exit 3
    uv run banking-pipelines run-daily --date 2026-12-12   # the inbox is empty: nothing new
    uv run banking-pipelines export-rates --date 2026-12-11

`apply-rate-changes` with a file lands that file first, then applies it. `tests/test_flow.py` runs
the whole flow, extracts included, twice against saved ECB and GLEIF answers.

## Commands

`uv run banking-pipelines --help` lists them all.

| Command | Does |
| :--- | :--- |
| `extract-ecb [--since MOMENT]` | Ask the ECB for rate changes since the last extract, and land the answer |
| `apply-rate-changes [FILE]` | Apply every landed ECB file not yet applied, oldest first |
| `load-gleif [--since DAY]` | Land GLEIF records changed since the last extract, reconcile, load them raw |
| `publish-gleif` | Build the typed LEI tables, check them, publish them |
| `run-daily --date DAY` | Land the inbox's statements, load each statement once, write the day's entries |
| `export-rates --date DAY` | Write one day's rates to CSV |
| `send-webhooks FILES...` | Send signed payment events to a receiver, as a payment processor would |
| `check-payments FILE` | Check a treasury payments file against its contract; quarantine bad rows |
| `load-rates FILE` | Lab 11's all-or-nothing insert of an ECB file (not part of the daily flow) |
| `show-settings` | Print the settings a run would use, with secrets hidden |

The webhook receiver runs with
`uv run uvicorn --factory banking_pipelines.webhooks:create_app --port 8015`.

Exit codes: 0 OK, 1 failed, 2 wrong options or arguments, 3 finished but quarantined something.

## Configuration

Settings come from `.env` (copy `.env.example`): each is `BANKING_` plus its name, such as
`BANKING_ECB_LOOK_BACK_DAYS=3`. A command's option beats `.env`. Secrets live only in `.env`,
never in code or the repository.

## Scheduled

Airflow is installed beside the project as a uv tool, so it never constrains the project's own
dependencies. The DAGs only run commands.

* `dags/ecb_rates_daily.py`: at 16:30 Frankfurt time on working days, after the ECB publishes:
  `extract-ecb`, `apply-rate-changes`, `run-daily`, `export-rates`.
* `dags/gleif_daily.py`: at 10:30 Frankfurt time every day, after GLEIF's 08:00 UTC golden copy:
  `load-gleif`, `publish-gleif`. GLEIF has its own DAG because it publishes every day, not on
  TARGET working days, and a GLEIF failure should not hold up rates and statements.

Both retry twice and run one at a time. Every task uses the pool `duckdb`, so the two DAGs never
write to DuckDB at once. Create it once:

    airflow pools set duckdb 1 "one DuckDB writer"

A step that exits 3 shows as skipped, not failed, so a retry cannot hide the quarantine, and the
steps after it still run.

## Upgrading from 0.3.0

The raw GLEIF table now keeps records as JSON. Drop the old flattened tables once, and the next
`load-gleif` reloads from `BANKING_GLEIF_START_DATE`:

    uv run python -c "import duckdb; duckdb.connect('data/warehouse.duckdb').execute('DROP SCHEMA IF EXISTS raw_gleif CASCADE; DROP SCHEMA IF EXISTS raw_gleif_staging CASCADE')"
    rm -rf data/warehouse.dlt/gleif

Until then `load-gleif` refuses to run and says so. `run_log` and `statements` gain their new
columns by themselves.

## How it is checked

    uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest --cov

CI runs the same checks on every pull request; `main` is protected. Tests run offline, on real
responses saved in `tests/fixtures/` and invented samples in `tests/samples/`.

## Design notes

* Decimal money throughout; rounding half to even, only at the end.
* Every pipeline step is safe to repeat: run it twice and nothing changes twice.
* Each source's watermark comes from its extract, never from loading.
* The plan behind the capstone is in [docs/capstone-plan.md](docs/capstone-plan.md).

## Teaching modules

These modules come from the early labs. The lab notebooks import them, so they stay, but the
pipeline does not use them:

| Module | What it teaches |
| :--- | :--- |
| `records` | Splitting a CSV line by hand, pairing headers with values |
| `validate` | Checking records with plain Python and keeping the reasons |
| `gleif` | Flattening one GLEIF record (the published LEI tables start from its fields), checking LEI codes |
| `dates` | Time zones and the TARGET calendar (2026 and 2027 only; other years raise an error) |
| `naming` | Naming files and checking currency codes |

## Layout

    src/banking_pipelines/   the package
    tests/                   tests, fixtures and samples
    dags/                    the Airflow DAGs
    schemas/iso20022/        official ISO 20022 schemas
    lab/                     the lab notebooks, each in three editor versions

The lab notebooks show the code as it was at each lab; `src/` is the current code.

## Licence

MIT. See [LICENSE](LICENSE).

## Data sources

| Data | Source | Terms |
| :--- | :--- | :--- |
| Euro reference exchange rates | [ECB Data Portal](https://data.ecb.europa.eu/) | Source: ECB statistics. |
| Legal Entity Identifier records | [GLEIF API](https://www.gleif.org/en/lei-data/gleif-api) | Public domain (CC0 1.0). |
| ISO 20022 message schemas (XSD) | [iso20022.org](https://www.iso20022.org/iso-20022-message-definitions) | Used and reproduced unchanged under the ISO 20022 IPR policy. |
| ISO 4217 currency minor units | [ISO 4217 List One](https://www.six-group.com/dam/download/financial-information/data-center/iso-currrency/lists/list-one.xml), from SIX, the maintenance agency | Published 2026-09-17. |

Real responses used by the tests are in `tests/fixtures/`, with their checksums.
