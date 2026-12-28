"""Route-only Stackemic surface for project analysis operations."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from stackemic import GET, POST, BaseModel, Stack
from stackemic.errors import ValidationError

from .contracts import ProjectResult


def _validated(operation: Callable[[], object]) -> ProjectResult:
    try:
        return cast(ProjectResult, operation())
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


class Project(Stack(BaseModel)):  # type: ignore[misc]
    """Read-only analysis tools for any catalog project."""

    __route__ = "project"

    @POST("inspect")
    def inspect(
        self, project_id: str | None = None, paths: list[str] | None = None
    ) -> ProjectResult:
        """Summarize the applications, models, stacks, endpoints, and diagnostics of a project."""

        return _validated(lambda: self.ctx.projects.analyzer(project_id).inspect(paths=paths))

    @POST("validate")
    def validate(
        self, project_id: str | None = None, paths: list[str] | None = None
    ) -> ProjectResult:
        """Report the errors and warnings that the static analysis finds in a project."""

        return _validated(lambda: self.ctx.projects.analyzer(project_id).validate(paths=paths))

    @POST("explain-endpoint")
    def explain_endpoint(
        self, endpoint_id: str, project_id: str | None = None, paths: list[str] | None = None
    ) -> ProjectResult:
        """Explain how one endpoint is built: its route, its parameters, and its source."""

        return _validated(
            lambda: self.ctx.projects.analyzer(project_id).explain_endpoint(
                endpoint_id, paths=paths
            )
        )

    @POST("graph-page")
    def graph_page(
        self,
        kind: str,
        project_id: str | None = None,
        page: int = 1,
        per_page: int = 50,
        query: str | None = None,
        path_prefix: str | None = None,
        revision: str | None = None,
        paths: list[str] | None = None,
    ) -> ProjectResult:
        """Read one page of one kind of project graph item, with an optional filter."""

        return _validated(
            lambda: self.ctx.projects.analyzer(project_id).graph_page(
                kind, page, per_page, query, path_prefix, revision, paths
            )
        )

    @POST("graph-search")
    def graph_search(
        self,
        query: str,
        project_id: str | None = None,
        kinds: list[str] | None = None,
        page: int = 1,
        per_page: int = 50,
        path_prefix: str | None = None,
        revision: str | None = None,
        paths: list[str] | None = None,
    ) -> ProjectResult:
        """Find project graph items by text, for example a model or an endpoint name."""

        return _validated(
            lambda: self.ctx.projects.analyzer(project_id).graph_search(
                query, kinds, page, per_page, path_prefix, revision, paths
            )
        )

    @POST("graph-item")
    def graph_item(
        self,
        kind: str,
        item_id: str,
        project_id: str | None = None,
        revision: str | None = None,
        paths: list[str] | None = None,
    ) -> ProjectResult:
        """Read one project graph item with the source that proves it."""

        return _validated(
            lambda: self.ctx.projects.analyzer(project_id).graph_item(
                kind, item_id, revision, paths
            )
        )

    @GET("graph", summary="Read the current project graph")
    def graph(self) -> ProjectResult:
        return _validated(lambda: self.ctx.projects.analyzer().graph())

    @GET("graph/manifest", summary="Read the current project graph manifest")
    def graph_manifest(self) -> ProjectResult:
        return _validated(lambda: self.ctx.projects.analyzer().graph_manifest())

    @GET("graph/{project_id}", summary="Read a selected project graph")
    def selected_graph(self, project_id: str) -> ProjectResult:
        return _validated(lambda: self.ctx.projects.analyzer(project_id).graph())

    @GET("graph/manifest/{project_id}", summary="Read a selected project graph manifest")
    def selected_graph_manifest(self, project_id: str) -> ProjectResult:
        return _validated(lambda: self.ctx.projects.analyzer(project_id).graph_manifest())


__all__ = ["Project"]
