import inspect
from pathlib import Path

import pytest
from stackemic import job, network
from stackemic.tooling.analysis.rules_method_kind import (
    ALLOWED_DECORATOR_OPTIONS,
    check_method_kinds,
)
from stackemic.tooling.analysis.source_index import index_source

METHOD_KIND_CODES = {
    "STACKEMIC_RESERVED_ROUTE_NAME",
    "STACKEMIC_METHOD_KIND_CONFLICT",
    "STACKEMIC_WATCH_PATH_REQUIRED",
    "STACKEMIC_WATCH_PARAMETERS",
    "STACKEMIC_DECORATOR_OPTION_UNKNOWN",
    "STACKEMIC_WATCH_FOLDER_PATH",
    "STACKEMIC_WATCH_FOLDER_GLOB",
    "STACKEMIC_WATCH_FOLDER_OVERLAP",
}


def diagnostics_for(body: str):
    source = (
        "from stackemic import BaseModel, GET, job, network, watch\nclass Feed(BaseModel):\n" + body
    )
    return check_method_kinds(index_source(Path("kinds.py"), source))


def test_valid_method_kinds_report_nothing() -> None:
    diagnostics = diagnostics_for(
        """    @GET("x")
    def read(self):
        return 1

    def get(self):
        return 1

    def helper(self):
        return 1

    @watch("a.json")
    def reload(self):
        return 1

    @job(schedule="daily")
    async def run(self):
        return 1

    @network(name="feed", ttl_seconds=5)
    async def consume(self):
        return 1
"""
    )
    assert not any(d.code in METHOD_KIND_CODES for d in diagnostics)


def test_reserved_route_name_rejects_a_kind_decorator() -> None:
    diagnostics = diagnostics_for(
        """    @watch("a.json")
    def get(self):
        return 1
"""
    )
    codes = [d.code for d in diagnostics]
    assert codes == ["STACKEMIC_RESERVED_ROUTE_NAME"]
    assert diagnostics[0].message == (
        "Feed.get is a reserved route name; use an HTTP decorator or no decorator."
    )
    assert diagnostics[0].range.start_line == 3


def test_kind_conflict_without_http_points_at_the_second_kind() -> None:
    diagnostics = diagnostics_for(
        """    @watch("a.json")
    @job
    def reload(self):
        return 1
"""
    )
    conflicts = [d for d in diagnostics if d.code == "STACKEMIC_METHOD_KIND_CONFLICT"]
    assert len(conflicts) == 1
    assert conflicts[0].message == (
        "Feed.reload must be exactly one of HTTP, watch, job, or network."
    )
    assert conflicts[0].range.start_line == 4


def test_kind_conflict_with_http_points_at_the_first_kind() -> None:
    diagnostics = diagnostics_for(
        """    @GET("x")
    @watch("a.json")
    def read(self):
        return 1
"""
    )
    conflicts = [d for d in diagnostics if d.code == "STACKEMIC_METHOD_KIND_CONFLICT"]
    assert len(conflicts) == 1
    assert conflicts[0].range.start_line == 4


def test_watch_without_a_path_is_rejected() -> None:
    diagnostics = diagnostics_for(
        """    @watch()
    def reload(self):
        return 1
"""
    )
    path_errors = [d for d in diagnostics if d.code == "STACKEMIC_WATCH_PATH_REQUIRED"]
    assert len(path_errors) == 1
    assert path_errors[0].message == "@watch needs a path: @watch('config/feed.json')."
    assert path_errors[0].range.start_line == 3


@pytest.mark.parametrize("signature", ["self, extra", ""])
def test_watch_method_must_take_only_self(signature: str) -> None:
    diagnostics = diagnostics_for(
        f"""    @watch("a.json")
    def reload({signature}):
        return 1
"""
    )
    parameter_errors = [d for d in diagnostics if d.code == "STACKEMIC_WATCH_PARAMETERS"]
    assert len(parameter_errors) == 1
    assert parameter_errors[0].message == ("@watch needs a method without parameters besides self.")
    assert parameter_errors[0].range.start_line == 4


@pytest.mark.parametrize("decorator", [job, network])
def test_every_option_of_a_method_kind_decorator_is_known(decorator) -> None:
    options = {
        name
        for name, parameter in inspect.signature(decorator).parameters.items()
        if parameter.kind is inspect.Parameter.KEYWORD_ONLY
    }
    assert ALLOWED_DECORATOR_OPTIONS[decorator.__name__] == options


def test_job_options_report_nothing() -> None:
    assert (
        diagnostics_for(
            """    @job(max_running=1, requirements={"labels": ["gpu"]}, routing=None)
    async def run(self):
        return 1
"""
        )
        == []
    )


def test_job_network_keyword_is_an_unknown_option() -> None:
    diagnostics = diagnostics_for(
        """    @job(network="gpu")
    async def run(self):
        return 1
"""
    )
    unknown = [d for d in diagnostics if d.code == "STACKEMIC_DECORATOR_OPTION_UNKNOWN"]
    assert len(unknown) == 1
    assert unknown[0].message == (
        "@job has no option 'network'. "
        "Options: max_running, queue, requirements, routing, schedule."
    )
    assert unknown[0].range.start_line == 3


def test_network_queue_keyword_is_an_unknown_option() -> None:
    diagnostics = diagnostics_for(
        """    @network(queue="gpu")
    async def consume(self):
        return 1
"""
    )
    unknown = [d for d in diagnostics if d.code == "STACKEMIC_DECORATOR_OPTION_UNKNOWN"]
    assert len(unknown) == 1
    assert unknown[0].message == (
        "@network has no option 'queue'. Options: name, permission, scope, ttl_seconds."
    )


def test_a_folder_at_the_location_root_is_valid() -> None:
    assert (
        diagnostics_for(
            """    @watch(Folder())
    def reload(self):
        pass
"""
        )
        == []
    )


def test_a_folder_path_that_escapes_is_reported_with_the_path_error() -> None:
    diagnostics = diagnostics_for(
        """    @watch(Folder("../x"))
    def reload(self):
        pass
"""
    )
    assert [d.code for d in diagnostics] == ["STACKEMIC_WATCH_FOLDER_PATH"]
    assert "'..'" in diagnostics[0].message


def test_a_bad_folder_glob_is_reported() -> None:
    diagnostics = diagnostics_for(
        """    @watch(Folder("a", include=("[x",)))
    def reload(self):
        pass
"""
    )
    assert [d.code for d in diagnostics] == ["STACKEMIC_WATCH_FOLDER_GLOB"]


def test_nested_folder_watchers_of_one_decorator_warn() -> None:
    diagnostics = diagnostics_for(
        """    @watch(a=Folder("p"), b=Folder("p/x"))
    def reload(self):
        pass
"""
    )
    assert [(d.code, d.severity, d.message) for d in diagnostics] == [
        ("STACKEMIC_WATCH_FOLDER_OVERLAP", "warning", "Folder watchers overlap: p and p/x")
    ]


def test_separate_folders_and_non_literal_arguments_report_nothing() -> None:
    assert (
        diagnostics_for(
            """    @watch(a=Folder("p"), b=Folder("q"), c=Folder(PATH), d=Folder("p", location=LOC))
    def reload(self):
        pass
"""
        )
        == []
    )


@pytest.mark.parametrize(
    ("first", "second", "overlap"),
    [
        ('"p", recursive=False', '"p/x"', False),
        ('"p/x"', '"p", recursive=False', False),
        ('"p", recursive=DEEP', '"p/x"', False),
        ('"p", recursive=True', '"p/x"', True),
        ('"p"', '"p/x", recursive=False', True),
        ('"p", recursive=False', '"p"', True),
    ],
)
def test_a_direct_folder_overlaps_only_the_same_folder(
    first: str, second: str, overlap: bool
) -> None:
    diagnostics = diagnostics_for(
        f"""    @watch(a=Folder({first}), b=Folder({second}))
    def reload(self):
        pass
"""
    )
    assert [d.code for d in diagnostics] == ["STACKEMIC_WATCH_FOLDER_OVERLAP"] * overlap
