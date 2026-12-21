"""Checks on the DAG files that need no Airflow: they run real commands, never fixtures."""

import re
from pathlib import Path

import pytest
import typer

from banking_pipelines.cli import app

DAGS = sorted((Path(__file__).parent.parent / "dags").glob("*.py"))


def commands() -> set[str]:
    group = typer.main.get_group(app)
    return set(group.commands)


@pytest.mark.parametrize("dag", DAGS, ids=lambda path: path.name)
def test_a_dag_uses_no_test_files(dag: Path) -> None:
    assert "tests/" not in dag.read_text(encoding="utf-8")


@pytest.mark.parametrize("dag", DAGS, ids=lambda path: path.name)
def test_a_dag_runs_only_commands_that_exist(dag: Path) -> None:
    # Commands are written f"{RUN} name ..." or RUN + " name ...".
    named = re.findall(r'(?:\{RUN\}|RUN \+ ")\s*([a-z][a-z-]*)', dag.read_text())
    assert named, dag.name
    assert set(named) <= commands()


def test_the_daily_dags_run_every_pipeline_step() -> None:
    text = "".join(dag.read_text(encoding="utf-8") for dag in DAGS)
    for step in (
        "extract-ecb",
        "apply-rate-changes",
        "load-gleif",
        "publish-gleif",
        "run-daily",
        "export-rates",
    ):
        assert step in text
