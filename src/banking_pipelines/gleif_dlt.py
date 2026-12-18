"""Load GLEIF LEI records with dlt: a REST API source, incremental, merged on the LEI."""

from pathlib import Path

import dlt
import duckdb
from dlt.common.pipeline import LoadInfo
from dlt.common.schema.typing import TSchemaContract
from dlt.pipeline.exceptions import PipelineStepFailed
from dlt.sources import DltSource
from dlt.sources.helpers.rest_client.paginators import PageNumberPaginator
from dlt.sources.rest_api import rest_api_source
from dlt.sources.rest_api.typing import RESTAPIConfig

# New tables and columns may appear; a column whose type changes stops the run.
CONTRACT: TSchemaContract = {
    "tables": "evolve",
    "columns": "evolve",
    "data_type": "freeze",
}


def since_filter(last_update: str) -> str:
    """Turn the cursor, a GLEIF timestamp or day, into GLEIF's filter: on or after that day."""
    return f">={last_update[:10]}"


def gleif_config(
    base_url: str, country: str, since: str, page_size: int = 200
) -> RESTAPIConfig:
    """Describe the GLEIF API to dlt: records for one country, updated on or after since."""
    return {
        "client": {
            "base_url": base_url,
            "paginator": PageNumberPaginator(
                base_page=1,
                page_param="page[number]",
                total_path="meta.pagination.lastPage",
            ),
        },
        "resource_defaults": {"primary_key": "id", "write_disposition": "merge"},
        "resources": [
            {
                "name": "lei_records",
                "endpoint": {
                    "path": "lei-records",
                    "data_selector": "data",
                    "params": {
                        "filter[entity.legalAddress.country]": country,
                        "sort": "registration.lastUpdateDate",
                        "page[size]": page_size,
                        "filter[registration.lastUpdateDate]": "{incremental.start_value}",
                    },
                    "incremental": {
                        "cursor_path": "attributes.registration.lastUpdateDate",
                        "initial_value": since,
                        "convert": since_filter,
                    },
                },
            }
        ],
    }


def gleif_source(
    base_url: str, country: str, since: str, page_size: int = 200
) -> DltSource:
    """Return a dlt source for GLEIF records, from gleif_config."""
    return rest_api_source(gleif_config(base_url, country, since, page_size))


def gleif_pipeline(database: Path) -> dlt.Pipeline:
    """Return the pipeline that loads GLEIF records into the raw_gleif schema of database.

    dlt keeps its own state, such as the cursor, in a folder beside the database:
    data/warehouse.duckdb has data/warehouse.dlt.
    """
    return dlt.pipeline(
        pipeline_name="gleif",
        destination=dlt.destinations.duckdb(str(database)),
        dataset_name="raw_gleif",
        pipelines_dir=str(database.with_suffix(".dlt")),
    )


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
    """Return what is wrong with the loaded LEI records: an empty list if nothing is."""
    checks = {
        "duplicate ids": (
            "SELECT count(*) - count(DISTINCT id) FROM raw_gleif.lei_records"
        ),
        "ids that are not the LEI": (
            "SELECT count(*) FROM raw_gleif.lei_records WHERE id <> attributes__lei"
        ),
        "records without a legal name": (
            "SELECT count(*) FROM raw_gleif.lei_records"
            " WHERE attributes__entity__legal_name__name IS NULL"
        ),
    }
    problems = []
    for problem, query in checks.items():
        row = connection.execute(query).fetchone() or (0,)
        if row[0]:
            problems.append(f"{problem}: {row[0]}")
    return problems
