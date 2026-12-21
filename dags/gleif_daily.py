"""GLEIF LEI records, every day after GLEIF's morning golden copy.

Land and load the records that changed, then check them and publish the consumer tables.

GLEIF has its own DAG because it keeps its own timetable: it publishes every day,
weekends included (its 08:00 UTC golden copy), not on TARGET working days like the ECB.
A GLEIF failure must not hold up rates and statements either. The DAGs share the
duckdb pool, so their steps never write to DuckDB at the same time.

The DAG only runs commands; the logic lives in banking-pipelines.
"""

from datetime import timedelta

import pendulum
from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import dag

PROJECT = "~/projects/banking-pipelines"
RUN = f"cd {PROJECT} && uv run banking-pipelines"
POOL = "duckdb"  # one slot, shared with ecb_rates_daily: DuckDB allows one writer


@dag(
    schedule="30 10 * * *",  # 10:30 every day: after the 08:00 UTC golden copy, all year
    start_date=pendulum.datetime(2026, 12, 1, tz="Europe/Berlin"),
    catchup=False,
    max_active_runs=1,
    default_args={
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
        "retry_exponential_backoff": True,
        "pool": POOL,
    },
    tags=["banking-pipelines"],
)
def gleif_daily() -> None:
    """Land and load GLEIF's changed records, then check and publish them."""
    load = BashOperator(
        task_id="load_gleif",
        bash_command=f"{RUN} load-gleif",
        execution_timeout=timedelta(minutes=30),
    )
    publish = BashOperator(task_id="publish_gleif", bash_command=f"{RUN} publish-gleif")
    load >> publish


gleif_daily()
