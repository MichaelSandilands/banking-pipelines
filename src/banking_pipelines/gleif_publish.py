"""Shape raw GLEIF records into typed tables for consumers: write, audit, then publish.

1. Write: build gleif.lei_entities_staging (one typed row per LEI, the fields
   gleif.flatten_lei_record picks) and gleif.lei_bics_staging (one row per BIC) from
   raw_gleif.lei_records.
2. Audit: check_load runs every check on the staging tables.
3. Publish: only if nothing is wrong, replace gleif.lei_entities and gleif.lei_bics
   from staging in one transaction. Otherwise the published tables are untouched.
"""

import duckdb

from banking_pipelines.gleif import is_valid_lei
from banking_pipelines.gleif_dlt import DATASET, TABLE

PUBLISH_RUNS = "gleif_publish"  # run_log's source
RAW = f"{DATASET}.{TABLE}"
ENTITIES = "gleif.lei_entities"
BICS = "gleif.lei_bics"

STAGE_ENTITIES = f"""
CREATE OR REPLACE TABLE {ENTITIES}_staging AS
SELECT
    id,
    attributes->>'$.lei' AS lei,
    attributes->>'$.entity.legalName.name' AS legal_name,
    attributes->>'$.entity.legalForm.id' AS legal_form,
    attributes->>'$.entity.status' AS entity_status,
    attributes->>'$.registration.status' AS registration_status,
    TRY_CAST(attributes->>'$.registration.lastUpdateDate' AS TIMESTAMPTZ)
        AS last_update,
    array_to_string(
        from_json(attributes->'$.entity.legalAddress.addressLines', '["VARCHAR"]'),
        ', '
    ) AS address,
    attributes->>'$.entity.legalAddress.city' AS city,
    attributes->>'$.entity.legalAddress.postalCode' AS postal_code,
    attributes->>'$.entity.legalAddress.country' AS country,
    _golden_copy_publish_date AS golden_copy_publish_date,
    _extracted_at AS extracted_at,
    _run_id AS run_id
FROM {RAW}
"""

STAGE_BICS = f"""
CREATE OR REPLACE TABLE {BICS}_staging AS
SELECT
    attributes->>'$.lei' AS lei,
    unnest(from_json(attributes->'$.bic', '["VARCHAR"]')) AS bic
FROM {RAW}
WHERE json_type(attributes->'$.bic') = 'ARRAY'
"""

CREATE_ENTITIES = f"""
CREATE OR REPLACE TABLE {ENTITIES} (
    lei VARCHAR PRIMARY KEY,
    legal_name VARCHAR NOT NULL,
    legal_form VARCHAR,
    entity_status VARCHAR,
    registration_status VARCHAR,
    last_update TIMESTAMPTZ NOT NULL,
    address VARCHAR,
    city VARCHAR,
    postal_code VARCHAR,
    country VARCHAR,
    golden_copy_publish_date TIMESTAMPTZ,
    extracted_at TIMESTAMPTZ,
    run_id VARCHAR
)
"""

CREATE_BICS = f"""
CREATE OR REPLACE TABLE {BICS} (
    lei VARCHAR NOT NULL,
    bic VARCHAR NOT NULL,
    PRIMARY KEY (lei, bic)
)
"""

# Each query counts the rows with one problem, in the staging tables.
CHECKS = {
    "duplicate ids": (f"SELECT count(*) - count(DISTINCT id) FROM {ENTITIES}_staging"),
    "ids that are not the LEI": (
        f"SELECT count(*) FROM {ENTITIES}_staging WHERE id IS DISTINCT FROM lei"
    ),
    "records without a legal name": (
        f"SELECT count(*) FROM {ENTITIES}_staging WHERE legal_name IS NULL"
    ),
    "records without a readable last update": (
        f"SELECT count(*) FROM {ENTITIES}_staging WHERE last_update IS NULL"
    ),
    "BICs that are not 8 or 11 letters and digits": (
        f"SELECT count(*) FROM {BICS}_staging"
        " WHERE NOT regexp_full_match(bic, '[A-Z]{6}[A-Z0-9]{2}([A-Z0-9]{3})?')"
    ),
}


def has_raw(connection: duckdb.DuckDBPyConnection) -> bool:
    """Return True if load-gleif has created the raw table."""
    row = connection.execute(
        "SELECT count(*) FROM information_schema.tables"
        " WHERE table_schema = ? AND table_name = ?",
        [DATASET, TABLE],
    ).fetchone()
    return bool(row and row[0])


def build_staging(connection: duckdb.DuckDBPyConnection) -> int:
    """Write the staging tables from the raw table; return how many records."""
    connection.execute("CREATE SCHEMA IF NOT EXISTS gleif")
    connection.execute(STAGE_ENTITIES)
    connection.execute(STAGE_BICS)
    return _count(connection, f"{ENTITIES}_staging")


def check_load(connection: duckdb.DuckDBPyConnection) -> list[str]:
    """Return what is wrong with the staged LEI records: an empty list if nothing is."""
    problems = []
    for problem, query in CHECKS.items():
        count = _scalar(connection, query)
        if count:
            problems.append(f"{problem}: {count}")
    leis = connection.execute(
        f"SELECT lei FROM {ENTITIES}_staging WHERE lei IS NOT NULL"
    ).fetchall()
    wrong = sum(1 for (lei,) in leis if not is_valid_lei(lei))
    if wrong:
        problems.append(f"LEIs whose check digits are wrong: {wrong}")
    staged = _count(connection, f"{ENTITIES}_staging")
    published = _published(connection)
    if staged < published:
        # GLEIF never removes a record: it lapses or retires it. Fewer means a bad build.
        problems.append(f"fewer records than already published: {staged} < {published}")
    return problems


def publish(connection: duckdb.DuckDBPyConnection) -> tuple[int, int]:
    """Replace the published tables from staging in one transaction; return their rows."""
    connection.execute("BEGIN TRANSACTION")
    try:
        connection.execute(CREATE_ENTITIES)
        connection.execute(
            f"INSERT INTO {ENTITIES}"
            f" SELECT * EXCLUDE (id) FROM {ENTITIES}_staging ORDER BY lei"
        )
        connection.execute(CREATE_BICS)
        connection.execute(
            f"INSERT INTO {BICS} SELECT DISTINCT lei, bic FROM {BICS}_staging"
            " ORDER BY lei, bic"
        )
    except duckdb.Error:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")
    return _count(connection, ENTITIES), _count(connection, BICS)


def _published(connection: duckdb.DuckDBPyConnection) -> int:
    """Return how many records are published now: 0 before the first publish."""
    row = connection.execute(
        "SELECT count(*) FROM information_schema.tables"
        " WHERE table_schema = 'gleif' AND table_name = 'lei_entities'"
    ).fetchone()
    return _count(connection, ENTITIES) if row and row[0] else 0


def _count(connection: duckdb.DuckDBPyConnection, table: str) -> int:
    return _scalar(connection, f"SELECT count(*) FROM {table}")


def _scalar(connection: duckdb.DuckDBPyConnection, query: str) -> int:
    return int((connection.execute(query).fetchone() or (0,))[0])
