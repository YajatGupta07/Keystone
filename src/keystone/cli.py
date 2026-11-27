"""Keystone command line interface (stubs; behaviour lands in later tasks)."""

import typer

app = typer.Typer(help="Keystone: a durable procurement agent.", no_args_is_help=True)

_STUB = "not implemented yet"


@app.command()
def run() -> None:
    """Run the agent on a procurement case."""
    typer.echo(_STUB)


@app.command()
def demo() -> None:
    """Run the scripted demo."""
    typer.echo(_STUB)


@app.command()
def serve() -> None:
    """Serve the MCP tools."""
    typer.echo(_STUB)


@app.command("bench-models")
def bench_models() -> None:
    """Benchmark candidate models."""
    typer.echo(_STUB)
