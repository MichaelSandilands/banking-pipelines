"""The banking-pipelines command: one entry point for every pipeline step."""

from enum import IntEnum

import typer

from banking_pipelines.settings import Settings

app = typer.Typer(no_args_is_help=True, add_completion=False)


@app.callback()
def main() -> None:
    """Pipelines for banking data."""


class ExitCode(IntEnum):
    """What a run's exit code tells the scheduler that started it."""

    OK = 0
    FAILED = 1  # the run could not finish: nothing it wrote can be trusted
    USAGE = 2  # wrong options or arguments: typer uses 2
    QUARANTINED = 3  # the run finished, but set rows aside for a person to check


@app.command()
def show_settings() -> None:
    """Print the settings a run would use, with secrets hidden."""
    typer.echo(Settings().model_dump_json(indent=2))
