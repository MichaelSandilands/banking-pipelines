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
    load_message,
    load_statement,
    quarantine,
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
        with pytest.raises(StatementRejected, match="no USD rate in the 7 days"):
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


def two_statements(samples_dir: Path, eur_name: str = "camt053_statement.xml") -> bytes:
    """Return a EUR sample with the USD sample's statement added: two accounts."""
    eur = (samples_dir / eur_name).read_text(encoding="utf-8")
    usd = (samples_dir / "camt053_usd_saturday.xml").read_text(encoding="utf-8")
    usd_stmt = usd[usd.index("    <Stmt>") : usd.index("</Stmt>") + len("</Stmt>")]
    at = eur.index("</Stmt>") + len("</Stmt>")
    return (eur[:at] + "\n" + usd_stmt + eur[at:]).encode("utf-8")


def test_each_statement_in_a_message_loads_with_its_own_id_and_account(
    connection: duckdb.DuckDBPyConnection, samples_dir: Path, xsd: Path
) -> None:
    result = load_message(connection, two_statements(samples_dir), xsd, "two.xml")
    assert (result.loaded, result.entries, result.problems) == (2, 7, [])
    assert connection.execute(
        "SELECT statement_id, account, entries, file FROM statements ORDER BY 1"
    ).fetchall() == [
        ("LABB-20261211-12345678", "IE04LABB99010012345678", 4, "two.xml"),
        ("LABB-20261212-55555555", "IE49LABB99010055555555", 3, "two.xml"),
    ]
    assert connection.execute(
        "SELECT DISTINCT statement_id, account FROM statement_entries ORDER BY 1"
    ).fetchall() == [
        ("LABB-20261211-12345678", "IE04LABB99010012345678"),
        ("LABB-20261212-55555555", "IE49LABB99010055555555"),
    ]


def test_one_bad_statement_does_not_stop_the_other(
    connection: duckdb.DuckDBPyConnection, samples_dir: Path, xsd: Path
) -> None:
    data = two_statements(samples_dir, "camt053_eur_does_not_add_up.xml")
    result = load_message(connection, data, xsd, "two.xml")
    assert (result.loaded, result.entries) == (1, 3)
    [problem] = result.problems
    assert problem.startswith("LABB-20261211-12345679: opening 12500.00")


def test_load_statement_loads_what_it_can_then_says_what_it_refused(
    connection: duckdb.DuckDBPyConnection, samples_dir: Path, xsd: Path, tmp_path: Path
) -> None:
    path = tmp_path / "two.xml"
    path.write_bytes(two_statements(samples_dir, "camt053_eur_does_not_add_up.xml"))
    with pytest.raises(StatementRejected, match="LABB-20261211-12345679: opening"):
        load_statement(connection, path, xsd)
    assert connection.execute("SELECT count(*) FROM statements").fetchone() == (1,)


def test_the_same_statement_in_another_file_is_already_loaded(
    connection: duckdb.DuckDBPyConnection, samples_dir: Path, xsd: Path
) -> None:
    alone = (samples_dir / "camt053_usd_saturday.xml").read_bytes()
    load_message(connection, alone, xsd, "alone.xml")
    result = load_message(connection, two_statements(samples_dir), xsd, "two.xml")
    assert (result.loaded, result.already, result.entries) == (1, 1, 4)


def test_a_statement_loaded_before_0_4_0_is_matched_by_its_file(
    connection: duckdb.DuckDBPyConnection, samples_dir: Path, xsd: Path
) -> None:
    path = samples_dir / "camt053_usd_saturday.xml"
    load_statement(connection, path, xsd)
    connection.execute("UPDATE statements SET statement_sha256 = NULL, file = NULL")
    assert load_statement(connection, path, xsd) is None
    changed = path.read_bytes().replace(b"PO 88231", b"PO 88232")
    result = load_message(connection, changed, xsd, "changed.xml")
    assert result.problems == [
        "LABB-20261212-55555555: loaded before, with other content"
    ]


def test_an_old_statements_table_gains_its_new_columns(
    samples_dir: Path, xsd: Path
) -> None:
    with duckdb.connect() as old:
        old.execute(
            "CREATE TABLE statements (statement_id VARCHAR PRIMARY KEY,"
            " sha256 VARCHAR NOT NULL, account VARCHAR NOT NULL,"
            " entries INTEGER NOT NULL, loaded_at TIMESTAMPTZ NOT NULL)"
        )
        result = load_message(
            old, (samples_dir / "camt053_statement.xml").read_bytes(), xsd, "f.xml"
        )
        assert result.loaded == 1
        assert old.execute("SELECT file FROM statements").fetchall() == [("f.xml",)]


def test_a_malformed_statement_refuses_the_message(
    connection: duckdb.DuckDBPyConnection, samples_dir: Path, xsd: Path
) -> None:
    text = (samples_dir / "camt053_statement.xml").read_text(encoding="utf-8")
    twice = text.replace("<Cd>OPBD</Cd>", "<Cd>CLBD</Cd>").encode("utf-8")
    with pytest.raises(StatementRejected, match="more than one CLBD balance"):
        load_message(connection, twice, xsd, "twice.xml")


def test_quarantine_copies_the_file_with_its_reason(
    samples_dir: Path, tmp_path: Path
) -> None:
    original = tmp_path / "inbox" / "camt053_statement.xml"
    original.parent.mkdir()
    shutil.copy(samples_dir / "camt053_statement.xml", original)
    copy = quarantine(original, tmp_path / "quarantine", "does not add up")
    assert copy.read_bytes() == original.read_bytes()
    assert (tmp_path / "quarantine" / "camt053_statement.xml.reason.txt").read_text(
        encoding="utf-8"
    ) == "does not add up\n"
