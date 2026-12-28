"""Filesystem-confined catalog of Stackemic projects."""

from __future__ import annotations

import hashlib
import os
import stat
import threading
import tomllib
from pathlib import Path
from typing import Sequence

from stackemic.runtime.application_service.file_exports import is_application_export_value

from .analyzer import ProjectService
from .source_tree import walk_source


class ProjectCatalogService:
    """Discover and access projects inside operator-configured roots."""

    def __init__(
        self,
        primary_root: Path | str,
        allowed_roots: Sequence[Path | str] | None = None,
    ) -> None:
        self.primary_root = self._configured_root(primary_root)
        roots = [self.primary_root]
        for configured in allowed_roots or ():
            root = self._configured_root(configured)
            if root not in roots:
                roots.append(root)
        self.allowed_roots = tuple(roots)
        self._analyzers: dict[str, ProjectService] = {}
        self._analyzers_lock = threading.RLock()

    def list_projects(
        self,
        *,
        page: int = 1,
        per_page: int = 50,
        query: str | None = None,
    ) -> dict[str, object]:
        self._check_pagination(page, per_page)
        projects = list(self._projects())
        if query:
            needle = query.casefold()
            projects = [
                project
                for project in projects
                if any(
                    needle in str(project[field]).casefold()
                    for field in ("name", "root", "project_id")
                )
            ]
        start = (page - 1) * per_page
        total = len(projects)
        pages = (total + per_page - 1) // per_page
        return {
            "allowed_roots": [str(root) for root in self.allowed_roots],
            "items": projects[start : start + per_page],
            "pagination": {
                "total": total,
                "page": page,
                "per_page": per_page,
                "pages": pages,
                "has_next": page < pages,
                "has_previous": page > 1,
            },
        }

    def get_project(self, project_id: str) -> dict[str, object]:
        project = next(
            (item for item in self._projects() if item["project_id"] == project_id), None
        )
        if project is None:
            raise ValueError(f"unknown project: {project_id}")
        return project

    def selected_project(self, project_id: str | None = None) -> dict[str, object]:
        return self.get_project(project_id) if project_id is not None else self._primary_project()

    def application_entry_points(self) -> tuple[dict[str, str], ...]:
        """Return declared app entry points from manifests inside trusted roots."""

        applications: list[dict[str, str]] = []
        for project in self._projects():
            manifest_value = project.get("manifest")
            if not isinstance(manifest_value, str):
                continue
            root = Path(str(project["root"])).resolve()
            data = self._manifest_data(Path(manifest_value), boundary=root)
            project_data = data.get("project")
            if not isinstance(project_data, dict):
                continue
            entry_points = project_data.get("entry-points")
            if not isinstance(entry_points, dict):
                continue
            app_group = entry_points.get("stackemic.apps")
            if not isinstance(app_group, dict):
                continue
            for raw_name, raw_value in sorted(app_group.items(), key=lambda item: str(item[0])):
                if (
                    not isinstance(raw_name, str)
                    or not raw_name
                    or raw_name != raw_name.strip()
                    or not isinstance(raw_value, str)
                    or not is_application_export_value(raw_value)
                ):
                    continue
                applications.append(
                    {
                        "app_name": raw_name,
                        "entry_point": raw_value.strip(),
                        "project_id": str(project["project_id"]),
                        "project_root": str(root),
                    }
                )
        return tuple(applications)

    def analyzer(self, project_id: str | None = None) -> ProjectService:
        project = self.selected_project(project_id)
        key = str(project["project_id"])
        with self._analyzers_lock:
            analyzer = self._analyzers.get(key)
            if analyzer is None or analyzer.project_name != project["name"]:
                analyzer = ProjectService(
                    str(project["root"]),
                    project_id=key,
                    project_name=str(project["name"]),
                )
                self._analyzers[key] = analyzer
            return analyzer

    def _primary_project(self) -> dict[str, object]:
        return next(project for project in self._projects() if project["primary"] is True)

    def _configured_root(self, value: Path | str) -> Path:
        candidate = Path(value).expanduser()
        if candidate.is_symlink():
            raise ValueError(f"Stackemic MCP configured root must not be a symlink: {candidate}")
        if not candidate.is_dir():
            raise ValueError(f"Stackemic MCP configured root must be a directory: {candidate}")
        return candidate.resolve()

    def _projects(self) -> tuple[dict[str, object], ...]:
        discovered: dict[str, dict[str, object]] = {}
        primary_manifest = self.primary_root / "pyproject.toml"
        primary_data = self._manifest_data(primary_manifest, boundary=self.primary_root)
        primary = self._record(
            self.primary_root,
            primary_manifest if primary_manifest.is_file() else None,
            primary_data,
            primary=True,
        )
        discovered[str(self.primary_root)] = primary
        for root in self.allowed_roots:
            for manifest in self._manifests(root):
                if manifest.is_symlink():
                    continue
                project_root = manifest.parent.resolve()
                try:
                    project_root.relative_to(root)
                except ValueError:
                    continue
                if str(project_root) in discovered:
                    continue
                data = self._manifest_data(manifest, boundary=root)
                if not _references_stackemic(data):
                    continue
                discovered[str(project_root)] = self._record(
                    project_root, manifest, data, primary=False
                )
        return tuple(
            sorted(
                discovered.values(),
                key=lambda item: (str(item["name"]).casefold(), str(item["root"])),
            )
        )

    def _manifests(self, root: Path) -> tuple[Path, ...]:
        manifests = [
            current / "pyproject.toml"
            for current, files in walk_source(root)
            if "pyproject.toml" in files
        ]
        return tuple(sorted(manifests, key=lambda path: path.as_posix()))

    @staticmethod
    def _manifest_data(manifest: Path, *, boundary: Path) -> dict[str, object]:
        descriptor = -1
        try:
            manifest.parent.resolve().relative_to(boundary)
            initial = manifest.lstat()
            if stat.S_ISLNK(initial.st_mode) or not stat.S_ISREG(initial.st_mode):
                return {}
            flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(manifest, flags)
            current = os.fstat(descriptor)
            if (
                not stat.S_ISREG(current.st_mode)
                or current.st_dev != initial.st_dev
                or current.st_ino != initial.st_ino
            ):
                return {}
            with os.fdopen(descriptor, "rb") as stream:
                descriptor = -1
                data = tomllib.load(stream)
        except (OSError, ValueError, tomllib.TOMLDecodeError):
            return {}
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _record(
        root: Path,
        manifest: Path | None,
        data: dict[str, object] | None = None,
        *,
        primary: bool,
    ) -> dict[str, object]:
        project = data.get("project", {}) if data else {}
        name = project.get("name") if isinstance(project, dict) else None
        return {
            "project_id": "project_" + hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:32],
            "name": name if isinstance(name, str) and name else root.name,
            "root": str(root),
            "primary": primary,
            "manifest": str(manifest) if manifest is not None else None,
        }

    @staticmethod
    def _check_pagination(page: int, per_page: int) -> None:
        if not 1 <= page:
            raise ValueError("page must be at least 1")
        if not 1 <= per_page <= 100:
            raise ValueError("per_page must be between 1 and 100")


def _references_stackemic(value: object) -> bool:
    if isinstance(value, str):
        return "stackemic" in value.casefold()
    if isinstance(value, dict):
        return any(_references_stackemic(item) for item in value.values())
    if isinstance(value, list):
        return any(_references_stackemic(item) for item in value)
    return False


__all__ = ["ProjectCatalogService"]
