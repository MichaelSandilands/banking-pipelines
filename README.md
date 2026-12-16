# banking-pipelines

[![CI](https://github.com/MichaelSandilands/banking-pipelines/actions/workflows/ci.yml/badge.svg)](https://github.com/MichaelSandilands/banking-pipelines/actions/workflows/ci.yml)

Python data pipelines of the kind a bank's data engineering team runs: typed, tested,
linted and reviewed. Built lab by lab in Phase 2 of a data engineering curriculum.

## What it shows

- A Python package in the `src/` layout, managed with uv and a lockfile
- Tests with pytest, linting and formatting with ruff, type checks with mypy
- Continuous integration on every pull request, with each action pinned to a full commit
- A protected `main` branch: nothing merges without a green build

## How to run it

    uv sync --locked
    uv run banking-pipelines

## How to check it

    uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest

CI runs the same four checks on every pull request.

## Layout

    src/banking_pipelines/   the package
    tests/                   tests, run by pytest
    lab/                     the lab notebooks, each in three editor versions
    .github/workflows/       the CI workflow

## Licence

MIT. See [LICENSE](LICENSE).

## Data sources

| Data | Source | Terms |
| :--- | :--- | :--- |
| Euro reference exchange rates | [ECB Data Portal](https://data.ecb.europa.eu/) | Source: ECB statistics. |
| Legal Entity Identifier records | [GLEIF API](https://www.gleif.org/en/lei-data/gleif-api) | Public domain (CC0 1.0). |
| ISO 20022 message schemas (XSD) | [iso20022.org](https://www.iso20022.org/iso-20022-message-definitions) | Used and reproduced unchanged under the ISO 20022 IPR policy. |

Real responses used by the tests are in `tests/fixtures/`, with their checksums.
