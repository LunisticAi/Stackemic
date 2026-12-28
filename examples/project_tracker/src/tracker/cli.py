"""The Typer application of the tracker."""

from tracker.app import api

cli = api.typer.application()
