"""Every working day after the ECB publishes: apply rate changes, load statements, export.

The DAG only runs commands. The logic lives in banking-pipelines, where it is typed and tested.
"""

from datetime import timedelta

import pendulum
from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import dag

PROJECT = "~/projects/banking-pipelines"
RUN = f"cd {PROJECT} && uv run banking-pipelines"
CHANGES = "tests/fixtures/ecb/ecb_exr_four_updated_after_week_ago.csv"


@dag(
    schedule="30 16 * * 1-5",  # 16:30 Monday to Friday, after the ECB publishes at 16:00
    start_date=pendulum.datetime(2026, 12, 1, tz="Europe/Berlin"),
    catchup=False,
    max_active_runs=1,  # one writer at a time: DuckDB allows only one
    default_args={
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
        "retry_exponential_backoff": True,
    },
    tags=["banking-pipelines"],
)
def ecb_rates_daily() -> None:
    """Apply the ECB's rate changes, load the day's statements, then export its rates."""
    apply_changes = BashOperator(
        task_id="apply_rate_changes",
        bash_command=f"{RUN} apply-rate-changes {CHANGES}",
    )
    statements = BashOperator(
        task_id="run_daily",
        bash_command=RUN + " run-daily --date {{ ds }}",
    )
    export = BashOperator(
        task_id="export_rates",
        bash_command=RUN + " export-rates --date {{ ds }}",
    )
    apply_changes >> statements >> export  # one after another: DuckDB has one writer


ecb_rates_daily()
