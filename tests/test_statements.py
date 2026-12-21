"""Tests for statements: rates on or before a day, euros half to even, totals, loading once."""

import shutil
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from banking_pipelines.db import create_tables, load_rates
from banking_pipelines.ecb import EcbRate
from banking_pipelines.frames import read_parquet
from banking_pipelines.iso20022 import Entry
from banking_pipelines.statements import (
    ENTRIES_SCHEMA,
    MissingRate,
    StatementRejected,
    check_totals,
    load_statement,
    rate_for,
    to_eur,
    write_entries,
)

FRIDAY = date(2026, 12, 11)


@pytest.fixture
def connection() -> Iterator[duckdb.DuckDBPyConnection]:
    """Return an in-memory warehouse with USD rates for 4 and 11 December."""
    with duckdb.connect() as connection:
        create_tables(connection)
        load_rates(
            connection,
            [
                EcbRate("USD", date(2026, 12, 4), Decimal("1.0790")),
                EcbRate("USD", FRIDAY, Decimal("1.0820")),
            ],
        )
        yield connection


@pytest.fixture
def xsd(iso20022_dir: Path) -> Path:
    """Return the camt.053 schema the samples follow."""
    return iso20022_dir / "camt.053.001.08.xsd"


def entry(amount: str, currency: str = "EUR") -> Entry:
    """Return a booked entry on 11 December for amount."""
    return Entry(
        "IE04LABB99010012345678", FRIDAY, FRIDAY, Decimal(amount), currency, None, None
    )


def test_rate_for_a_working_day_is_that_days(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    assert rate_for(connection, "USD", FRIDAY) == (FRIDAY, Decimal("1.082000"))


def test_rate_for_a_weekend_is_the_last_working_days(
    connection: duckdb.DuckDBPyConnection,
) -> None:
    assert rate_for(connection, "USD", date(2026, 12, 13)) == (
        FRIDAY,
        Decimal("1.082000"),
    )


def test_euros_need_no_rate(connection: duckdb.DuckDBPyConnection) -> None:
    assert rate_for(connection, "EUR", date(2026, 12, 13)) == (
        date(2026, 12, 13),
        Decimal(1),
    )


@pytest.mark.parametrize(
    ("currency", "day"),
    [("USD", date(2026, 12, 3)), ("USD", date(2026, 12, 19)), ("GBP", FRIDAY)],
)
def test_rate_for_refuses_when_there_is_no_recent_rate(
    connection: duckdb.DuckDBPyConnection, currency: str, day: date
) -> None:
    with pytest.raises(MissingRate, match=f"no {currency} rate"):
        rate_for(connection, currency, day)


@pytest.mark.parametrize(
    ("amount", "rate", "expected"),
    [
        ("2164.00", "1.082", "2000.00"),
        ("-100.01", "1.082", "-92.43"),
        ("0.25", "2", "0.12"),
        ("0.35", "2", "0.18"),
        ("-0.25", "2", "-0.12"),
    ],
)
def test_to_eur_rounds_half_to_even(amount: str, rate: str, expected: str) -> None:
    assert to_eur(Decimal(amount), Decimal(rate)) == Decimal(expected)


def test_totals_that_add_up_have_no_problems() -> None:
    balances = {"OPBD": Decimal("100.00"), "CLBD": Decimal("70.50")}
    assert check_totals(balances, [entry("20.50"), entry("-50.00")]) == []


def test_totals_that_do_not_add_up_say_by_how_much() -> None:
    balances = {"OPBD": Decimal("100.00"), "CLBD": Decimal("70.51")}
    assert check_totals(balances, [entry("20.50"), entry("-50.00")]) == [
        "opening 100.00 plus movements -29.50 is 70.50, but closing is 70.51"
    ]


def test_totals_need_both_balances() -> None:
    assert check_totals({}, []) == ["no OPBD or PRCD balance", "no CLBD balance"]
    assert check_totals({"OPBD": Decimal(1)}, []) == ["no CLBD balance"]
    assert check_totals({"CLBD": Decimal(1)}, []) == ["no OPBD or PRCD balance"]


def test_prcd_opens_when_there_is_no_opbd() -> None:
    balances = {"PRCD": Decimal("100.00"), "CLBD": Decimal("70.50")}
    assert check_totals(balances, [entry("20.50"), entry("-50.00")]) == []


def test_opbd_beats_prcd() -> None:
    balances = {
        "PRCD": Decimal("90.00"),
        "OPBD": Decimal("100.00"),
        "CLBD": Decimal("70.50"),
    }
    assert check_totals(balances, [entry("20.50"), entry("-50.00")]) == []


def test_a_statement_loads_once(
    connection: duckdb.DuckDBPyConnection, samples_dir: Path, xsd: Path
) -> None:
    path = samples_dir / "camt053_usd_saturday.xml"
    assert load_statement(connection, path, xsd) == 3
    assert load_statement(connection, path, xsd) is None
    rows = connection.execute(
        "SELECT line, amount, rate_date, amount_eur FROM statement_entries ORDER BY line"
    ).fetchall()
    assert rows == [
        (1, Decimal("2164.00"), FRIDAY, Decimal("2000.00")),
        (2, Decimal("-541.00"), FRIDAY, Decimal("-500.00")),
        (3, Decimal("-100.01"), FRIDAY, Decimal("-92.43")),
    ]


def test_a_statement_that_does_not_add_up_is_rejected(
    connection: duckdb.DuckDBPyConnection, samples_dir: Path, xsd: Path
) -> None:
    with pytest.raises(StatementRejected, match="but closing is 10159.75"):
        load_statement(connection, samples_dir / "camt053_eur_does_not_add_up.xml", xsd)
    assert connection.execute("SELECT count(*) FROM statements").fetchone() == (0,)


def test_a_statement_that_breaks_the_schema_is_rejected(
    connection: duckdb.DuckDBPyConnection, samples_dir: Path, xsd: Path, tmp_path: Path
) -> None:
    path = tmp_path / "broken.xml"
    text = (samples_dir / "camt053_statement.xml").read_text(encoding="utf-8")
    path.write_text(
        text.replace("<ElctrncSeqNb>239<", "<ElctrncSeqNb>two<"), encoding="utf-8"
    )
    with pytest.raises(StatementRejected, match="breaks the schema"):
        load_statement(connection, path, xsd)


def test_a_file_that_is_not_xml_is_rejected(
    connection: duckdb.DuckDBPyConnection, xsd: Path, tmp_path: Path
) -> None:
    path = tmp_path / "statement.xml"
    path.write_text("not xml", encoding="utf-8")
    with pytest.raises(StatementRejected, match="not safe, well-formed XML"):
        load_statement(connection, path, xsd)


def test_the_same_statement_with_other_content_is_rejected(
    connection: duckdb.DuckDBPyConnection, samples_dir: Path, xsd: Path, tmp_path: Path
) -> None:
    load_statement(connection, samples_dir / "camt053_usd_saturday.xml", xsd)
    changed = tmp_path / "changed.xml"
    shutil.copy(samples_dir / "camt053_usd_saturday.xml", changed)
    changed.write_text(
        changed.read_text(encoding="utf-8").replace("PO 88231", "PO 88232"),
        encoding="utf-8",
    )
    with pytest.raises(StatementRejected, match="loaded before, with other content"):
        load_statement(connection, changed, xsd)


def test_a_missing_rate_rejects_the_whole_statement(
    samples_dir: Path, xsd: Path
) -> None:
    with duckdb.connect() as empty:
        create_tables(empty)
        with pytest.raises(MissingRate):
            load_statement(empty, samples_dir / "camt053_usd_saturday.xml", xsd)
        assert empty.execute("SELECT count(*) FROM statement_entries").fetchone() == (
            0,
        )


def test_write_entries_writes_one_days_entries_with_the_schema(
    connection: duckdb.DuckDBPyConnection, samples_dir: Path, xsd: Path, tmp_path: Path
) -> None:
    load_statement(connection, samples_dir / "camt053_usd_saturday.xml", xsd)
    path = tmp_path / "entries.parquet"
    assert write_entries(connection, date(2026, 12, 12), path) == 3
    table = read_parquet(path, ENTRIES_SCHEMA)
    assert table.column("amount_eur").to_pylist()[0] == Decimal("2000.00")
    assert write_entries(connection, FRIDAY, tmp_path / "none.parquet") == 0


def test_a_statement_without_entries_loads(
    connection: duckdb.DuckDBPyConnection, samples_dir: Path, xsd: Path, tmp_path: Path
) -> None:
    text = (samples_dir / "camt053_usd_saturday.xml").read_text(encoding="utf-8")
    quiet = text[: text.index("      <Ntry>")] + text[text.index("    </Stmt>") :]
    path = tmp_path / "quiet.xml"
    path.write_text(quiet.replace("6522.99", "5000.00"), encoding="utf-8")
    assert load_statement(connection, path, xsd) == 0
