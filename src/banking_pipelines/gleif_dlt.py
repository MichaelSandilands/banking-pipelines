"""Load landed GLEIF pages into the raw layer with dlt: one row per LEI, merged on it.

The raw table, raw_gleif.lei_records, keeps each record as GLEIF sent it: with
max_table_nesting = 0, attributes, relationships and links stay JSON columns, one row
per record, and no child tables. Each row also says where it came from:

* _golden_copy_publish_date: the GLEIF golden copy the page was served from;
* _extracted_at: when the page was received;
* _run_id: the run that extracted it;
* _landed_file: the landed page it was read from.

dlt reads the pages from landing, never from the network: what is loaded is exactly
what was landed.
"""

from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import dlt
import duckdb
from dlt.common.pipeline import LoadInfo
from dlt.common.schema.typing import TSchemaContract
from dlt.pipeline.exceptions import PipelineStepFailed
from dlt.sources import DltSource

from banking_pipelines.gleif_extract import read_page
from banking_pipelines.landing import LandedFile, read_landed

# New tables and columns may appear; a column whose type changes stops the run.
CONTRACT: TSchemaContract = {
    "tables": "evolve",
    "columns": "evolve",
    "data_type": "freeze",
}
PIPELINE = "gleif_raw"
DATASET = "raw_gleif"
TABLE = "lei_records"


def _last_update(record: dict[str, Any]) -> str:
    """Return a record's lastUpdateDate: ISO 8601 UTC text, which sorts as time does."""
    return str(record["attributes"]["registration"]["lastUpdateDate"])


def page_records(
    landing: Path, pages: Sequence[LandedFile]
) -> Iterator[dict[str, Any]]:
    """Yield one record per LEI from landed pages, with where it came from.

    An LEI can arrive twice when a window overlaps the last one, or a record moves
    while we page. The newest version is kept; between equals, the later page.
    """
    latest: dict[str, dict[str, Any]] = {}
    for landed in pages:
        page = read_page(read_landed(landing, landed))
        published = page["meta"]["goldenCopy"]["publishDate"]
        for record in page["data"]:
            current = latest.get(record["id"])
            if current is None or _last_update(record) >= _last_update(current):
                latest[record["id"]] = {
                    **record,
                    "_golden_copy_publish_date": published,
                    "_extracted_at": landed.received_at,
                    "_run_id": landed.run_id,
                    "_landed_file": landed.file,
                }
    yield from latest.values()


def gleif_source(landing: Path, pages: Sequence[LandedFile]) -> DltSource:
    """Return a dlt source of the records in landed pages, kept as JSON, merged on id."""

    @dlt.resource(
        name=TABLE,
        primary_key="id",
        write_disposition="merge",
        columns={
            "_golden_copy_publish_date": {"data_type": "timestamp"},
            "_extracted_at": {"data_type": "timestamp"},
        },
    )
    def lei_records() -> Iterator[dict[str, Any]]:
        yield from page_records(landing, pages)

    @dlt.source(name="gleif")
    def gleif() -> Any:
        return lei_records

    source = gleif()
    source.max_table_nesting = 0  # attributes, relationships, links: JSON columns
    return source


def gleif_pipeline(database: Path) -> dlt.Pipeline:
    """Return the pipeline that loads GLEIF records into the raw_gleif schema of database.

    dlt keeps its own state in a folder beside the database: data/warehouse.duckdb
    has data/warehouse.dlt.
    """
    return dlt.pipeline(
        pipeline_name=PIPELINE,
        destination=dlt.destinations.duckdb(str(database)),
        dataset_name=DATASET,
        pipelines_dir=str(database.with_suffix(".dlt")),
    )


def has_old_layout(connection: duckdb.DuckDBPyConnection) -> bool:
    """Return True if raw_gleif.lei_records still has 0.3.0's flattened columns."""
    row = connection.execute(
        "SELECT count(*) FROM information_schema.columns"
        " WHERE table_schema = ? AND table_name = ? AND column_name = 'attributes__lei'",
        [DATASET, TABLE],
    ).fetchone()
    return bool(row and row[0])


def loaded_rows(pipeline: dlt.Pipeline, table: str) -> int:
    """Return how many rows the pipeline's last run loaded into table."""
    trace = pipeline.last_trace
    if trace is None or trace.last_normalize_info is None:
        return 0
    return int(trace.last_normalize_info.row_counts.get(table, 0))


def new_columns(info: LoadInfo) -> int:
    """Return how many columns a run added to the schema, in every table."""
    return sum(
        len(table.get("columns", {}))
        for package in info.load_packages
        for table in package.schema_update.values()
    )


def failure_reason(error: PipelineStepFailed) -> str:
    """Return the first line of why a step failed, without the offending data."""
    message = getattr(error.exception, "failed_message", None) or str(error.exception)
    return str(message).splitlines()[0].split(" Offending data item")[0]


def check_load(connection: duckdb.DuckDBPyConnection) -> list[str]:
    """Return what is wrong with the raw LEI records: an empty list if nothing is."""
    table = f"{DATASET}.{TABLE}"
    checks = {
        "duplicate ids": f"SELECT count(*) - count(DISTINCT id) FROM {table}",
        "ids that are not the LEI": (
            f"SELECT count(*) FROM {table}"
            " WHERE id IS DISTINCT FROM attributes->>'$.lei'"
        ),
        "records without a legal name": (
            f"SELECT count(*) FROM {table}"
            " WHERE attributes->>'$.entity.legalName.name' IS NULL"
        ),
    }
    problems = []
    for problem, query in checks.items():
        row = connection.execute(query).fetchone() or (0,)
        if row[0]:
            problems.append(f"{problem}: {row[0]}")
    return problems
