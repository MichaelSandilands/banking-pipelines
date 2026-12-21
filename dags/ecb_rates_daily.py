"""ECB rates and statements, every working day after the ECB publishes.

Extract and apply the ECB's rate changes, load the day's statements, then export the
day's rates. The DAG only runs commands. The logic lives in banking-pipelines, where it is typed and
tested, and its settings come from the project's .env.
"""

from datetime import timedelta

import pendulum
from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import dag

PROJECT = "~/projects/banking-pipelines"
RUN = f"cd {PROJECT} && uv run banking-pipelines"
POOL = "duckdb"  # one slot, shared with gleif_daily: DuckDB allows one writer
QUARANTINED = 3  # the step finished but set something aside: shown as skipped


@dag(
    schedule="30 16 * * 1-5",  # 16:30 Monday to Friday, after the ECB publishes at 16:00
    start_date=pendulum.datetime(2026, 12, 1, tz="Europe/Berlin"),
    catchup=False,
    max_active_runs=1,  # one writer at a time: DuckDB allows only one
    default_args={
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
        "retry_exponential_backoff": True,
        "pool": POOL,
    },
    tags=["banking-pipelines"],
)
def ecb_rates_daily() -> None:
    """Extract the ECB's rate changes, apply them, load statements, export rates."""
    extract = BashOperator(
        task_id="extract_ecb",
        bash_command=f"{RUN} extract-ecb",
        execution_timeout=timedelta(minutes=30),  # the ECB can take minutes to answer
    )
    apply_changes = BashOperator(
        task_id="apply_rate_changes",
        bash_command=f"{RUN} apply-rate-changes",
        # A quarantined file is not retried: a retry would find nothing new, exit 0,
        # and hide it. Skipped shows that a person needs to look.
        skip_on_exit_code=QUARANTINED,
    )
    statements = BashOperator(
        task_id="run_daily",
        bash_command=RUN + " run-daily --date {{ ds }}",
        skip_on_exit_code=QUARANTINED,
        trigger_rule="none_failed",  # runs after a quarantine, not after a failure
    )
    export = BashOperator(
        task_id="export_rates",
        bash_command=RUN + " export-rates --date {{ ds }}",
        trigger_rule="none_failed",
    )
    extract >> apply_changes >> statements >> export  # one after another


ecb_rates_daily()
