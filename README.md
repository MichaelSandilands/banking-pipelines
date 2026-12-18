# banking-pipelines

[![CI](https://github.com/MichaelSandilands/banking-pipelines/actions/workflows/ci.yml/badge.svg)](https://github.com/MichaelSandilands/banking-pipelines/actions/workflows/ci.yml)

A daily "cash and counterparties" pipeline of the kind a bank's data engineering team runs:
exchange rates, counterparty records, bank statements and payment events, each checked, loaded
once, and recorded. Typed, tested to 100% coverage, linted, and run by Apache Airflow.

## What it does

| Step | Source | What happens |
| :--- | :--- | :--- |
| Rates | ECB Data Portal | Changes since the last run, with a look-back, merged idempotently; schema drift stops the run |
| Counterparties | GLEIF API | Loaded incrementally with dlt; a changed type stops the load; checks after every load |
| Statements | ISO 20022 camt.053 files | Validated against the XSD, control totals checked, converted to EUR at the day's rate (half to even), loaded once |
| Payment events | Webhooks | Signed (Standard Webhooks), replays refused, each event recorded once and applied in order |
| Outputs | DuckDB | Parquet files with explicit schemas; a run log with counts and status for every run |

Bad input is never dropped: it goes to `data/quarantine/` with its reason, and the run says so with
exit code 3.

## Run it in two minutes, offline

    uv sync --locked
    mkdir -p data/inbox/statements && cp tests/samples/camt053_*.xml data/inbox/statements/
    uv run banking-pipelines load-rates tests/fixtures/ecb/ecb_exr_2026-11-02_2026-12-11.csv
    uv run banking-pipelines run-daily --date 2026-12-12   # loads two statements, quarantines one
    uv run banking-pipelines run-daily --date 2026-12-12   # loads nothing new

`uv run banking-pipelines --help` lists every command.

## Scheduled

`dags/ecb_rates_daily.py` runs the daily steps at 16:30 Frankfurt time on working days, after the
ECB publishes, with retries and one run at a time. Airflow is installed beside the project as a uv
tool, so it never constrains the project's own dependencies.

## How it is checked

    uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest --cov

CI runs the same checks on every pull request; `main` is protected. Tests run offline, on real
responses saved in `tests/fixtures/` and invented samples in `tests/samples/`.

## Design notes

* Decimal money throughout; rounding half to even, only at the end.
* Every load is idempotent: run it twice and nothing changes.
* Configuration and secrets come from `.env`, never from code or the repository.
* The plan behind the capstone is in [docs/capstone-plan.md](docs/capstone-plan.md).

## Layout

    src/banking_pipelines/   the package
    tests/                   tests, fixtures and samples
    dags/                    the Airflow DAG
    schemas/iso20022/        official ISO 20022 schemas
    lab/                     the lab notebooks, each in three editor versions

## Licence

MIT. See [LICENSE](LICENSE).

## Data sources

| Data | Source | Terms |
| :--- | :--- | :--- |
| Euro reference exchange rates | [ECB Data Portal](https://data.ecb.europa.eu/) | Source: ECB statistics. |
| Legal Entity Identifier records | [GLEIF API](https://www.gleif.org/en/lei-data/gleif-api) | Public domain (CC0 1.0). |
| ISO 20022 message schemas (XSD) | [iso20022.org](https://www.iso20022.org/iso-20022-message-definitions) | Used and reproduced unchanged under the ISO 20022 IPR policy. |

Real responses used by the tests are in `tests/fixtures/`, with their checksums.
