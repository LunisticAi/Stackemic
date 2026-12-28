from __future__ import annotations

import pytest
from stackemic import BaseModel, Stack
from stackemic.core.contracts.docs import EndpointDoc, class_doc_payload, merge_endpoint_doc


def test_merge_endpoint_doc_uses_docstring_summary_and_description_as_fallback():
    class _Example:
        """Example method docs.

        Canonical fallback for endpoint detail text.
        """

        def method(self):
            """List example items.

            Include details in the description.
            """

    payload = merge_endpoint_doc({}, _Example.method)
    assert payload["summary"] == "List example items."
    assert payload["description"] == "Include details in the description."
    assert payload["parameters"] == {}


def test_merge_endpoint_doc_keeps_plain_docstrings_exactly_unchanged():
    class _Task:
        def get(self, done):
            """List tasks.

            Return tasks visible to the caller.

            Results stay ordered by creation time.
            """

    payload = merge_endpoint_doc(None, _Task.get)
    assert payload["summary"] == "List tasks."
    assert (
        payload["description"]
        == "Return tasks visible to the caller.\n\nResults stay ordered by creation time."
    )
    assert payload["parameters"] == {}


def test_merge_endpoint_doc_parses_args_section_and_strips_it_from_description():
    class _Task:
        def get(self, done):
            """List tasks.

            Return tasks visible to the caller.

            Args:
                done: Filter by completion state. Omit to include every task.
            """

    payload = merge_endpoint_doc(None, _Task.get)
    assert payload["summary"] == "List tasks."
    assert payload["description"] == "Return tasks visible to the caller."
    assert payload["parameters"] == {
        "done": "Filter by completion state. Omit to include every task.",
    }


def test_merge_endpoint_doc_parses_typed_labels_without_publishing_the_type():
    class _Task:
        def get(self, done):
            """List tasks.

            Args:
                done (bool | None): Filter by completion state.
            """

    payload = merge_endpoint_doc(None, _Task.get)
    assert payload["parameters"] == {"done": "Filter by completion state."}
    assert "bool" not in payload["description"]


def test_merge_endpoint_doc_supports_continuations_and_paragraphs():
    class _Task:
        def get(self, done, title):
            """List tasks.

            Args:
                done: Filter by completion state. Omit the
                    value to include every task.

                    Completed tasks stay visible for auditors.
                title (str): Exact title to match.
            """

    payload = merge_endpoint_doc(None, _Task.get)
    assert payload["parameters"] == {
        "done": (
            "Filter by completion state. Omit the value to include every task.\n\n"
            "Completed tasks stay visible for auditors."
        ),
        "title": "Exact title to match.",
    }
    assert payload["description"] == ""


def test_merge_endpoint_doc_ignores_args_headings_inside_fenced_code():
    class _Task:
        def get(self, done):
            """List tasks.

            Example:

            ```
            Args:
                done: not real documentation
            ```

            Args:
                done: Filter by completion state.
            """

    payload = merge_endpoint_doc(None, _Task.get)
    assert payload["parameters"] == {"done": "Filter by completion state."}
    assert "not real documentation" in payload["description"]


def test_merge_endpoint_doc_ends_args_at_next_top_level_section():
    class _Task:
        def get(self, done):
            """List tasks.

            Args:
                done: Filter by completion state.

            Returns:
                Matching tasks in canonical order.
            """

    payload = merge_endpoint_doc(None, _Task.get)
    assert payload["parameters"] == {"done": "Filter by completion state."}
    assert payload["description"] == "Returns:\n    Matching tasks in canonical order."


def test_merge_endpoint_doc_rejects_duplicate_argument_entries():
    class _Task:
        def get(self, done):
            """List tasks.

            Args:
                done: First filter text.
                done: Second filter text.
            """

    with pytest.raises(ValueError, match=r"_Task\.get.*done.*more than once"):
        merge_endpoint_doc(None, _Task.get)


def test_merge_endpoint_doc_rejects_malformed_entries():
    class _Task:
        def get(self, done):
            """List tasks.

            Args:
                done Filter text missing its colon.
            """

    with pytest.raises(ValueError, match=r"_Task\.get.*missing its colon"):
        merge_endpoint_doc(None, _Task.get)


def test_merge_endpoint_doc_rejects_unknown_argument_names():
    class _Task:
        def get(self, done):
            """List tasks.

            Args:
                ghost: Documentation for an argument that does not exist.
            """

    with pytest.raises(ValueError, match=r"_Task\.get.*ghost"):
        merge_endpoint_doc(None, _Task.get)


def test_merge_endpoint_doc_rejects_self_and_variadic_documentation():
    class _Task:
        def get(self, done, *extra):
            """List tasks.

            Args:
                self: The stack instance.
                extra: Extra positional filters.
            """

    with pytest.raises(ValueError, match=r"_Task\.get.*self.*not a publishable"):
        merge_endpoint_doc(None, _Task.get)

    class _Other:
        def get(self, done, *extra):
            """List tasks.

            Args:
                extra: Extra positional filters.
            """

    with pytest.raises(ValueError, match=r"_Other\.get.*extra.*not a publishable"):
        merge_endpoint_doc(None, _Other.get)


def test_merge_endpoint_doc_leaves_entryless_args_header_as_narrative():
    class _Task:
        def get(self, done):
            """List tasks.

            Args:
            done: Unindented text is not part of the section.
            """

    payload = merge_endpoint_doc(None, _Task.get)
    assert payload["parameters"] == {}
    assert payload["summary"] == "List tasks."
    assert payload["description"] == ("Args:\ndone: Unindented text is not part of the section.")


def test_merge_endpoint_doc_merges_explicit_doc_parameters_over_parsed():
    class _Task:
        def get(self, done, title):
            """List tasks.

            Args:
                done: Parsed filter text.
            """

    payload = merge_endpoint_doc(
        {"parameters": {"done": "Explicit filter text.", "title": "Explicit title."}},
        _Task.get,
    )
    assert payload["parameters"] == {
        "done": "Explicit filter text.",
        "title": "Explicit title.",
    }


def test_merge_endpoint_doc_takes_parsed_entries_when_doc_payload_has_no_parameters():
    class _Task:
        def get(self, done):
            """List tasks.

            Args:
                done: Filter by completion state.
            """

    payload = merge_endpoint_doc({"summary": "List tasks."}, _Task.get)
    assert payload["summary"] == "List tasks."
    assert payload["parameters"] == {"done": "Filter by completion state."}


def test_merge_endpoint_doc_validates_explicit_parameter_names():
    class _Task:
        def get(self, done):
            """List tasks."""

    with pytest.raises(ValueError, match=r"_Task\.get.*ghost"):
        merge_endpoint_doc({"parameters": {"ghost": "Unknown."}}, _Task.get)


def test_endpoint_doc_payload_preserves_explicit_parameters():
    class _Task:
        def get(self, done):
            """List tasks.

            Args:
                done: Parsed filter text.
            """

    explicit = EndpointDoc(summary="List tasks.", parameters={"done": "Explicit."})
    assert explicit.to_dict()["parameters"] == {"done": "Explicit."}

    payload = merge_endpoint_doc(explicit, _Task.get)
    assert payload["summary"] == "List tasks."
    assert payload["parameters"] == {"done": "Explicit."}

    payload = merge_endpoint_doc(EndpointDoc(summary="List tasks."), _Task.get)
    assert payload["parameters"] == {"done": "Parsed filter text."}


def test_class_doc_payload_graph_owns_only_authored_stack_docs():
    class _Model(BaseModel):
        """Model summary."""

        __tablename__ = "docstring_docs_graph_owner"
        id: int

        def get(self):
            """Endpoint summary."""

    class _Stack(Stack(_Model)):
        """Stack summary.

        Stack details.
        """

    graph = _Stack.get_config()
    assert graph.stacks[next(iter(graph.stacks))].doc == {
        "summary": "Stack summary.",
        "description": "Stack details.",
    }
    assert class_doc_payload(_Model)["summary"] == "Model summary."
    assert merge_endpoint_doc(None, _Model.get)["summary"] == "Endpoint summary."

    class _Undocumented(Stack(_Model)):
        pass

    assert class_doc_payload(_Undocumented) == {"summary": "", "description": ""}
    assert next(iter(_Undocumented.get_config().stacks.values())).doc == {
        "summary": "",
        "description": "",
    }


def test_class_doc_payload_exposes_model_and_stack_texts_for_frontend_docs():
    class _Model(BaseModel):
        """Runtime model docs.

        Used by frontend and runtime payload readers.
        """

        __tablename__ = "docstring_docs_models"
        id: int

    _StackBase = Stack(_Model)

    class _Stack(_StackBase):
        """Runtime stack docs.

        Used by frontend and runtime payload readers.
        """

    stack_payload = class_doc_payload(_Stack)
    model_payload = class_doc_payload(_Model)
    assert model_payload["summary"] == "Runtime model docs."
    assert model_payload["description"] == "Used by frontend and runtime payload readers."
    assert stack_payload["summary"] == "Runtime stack docs."
    assert stack_payload["description"] == "Used by frontend and runtime payload readers."


def test_class_doc_payload_uses_string_docs_override_before_docstring():
    class _Model(BaseModel):
        """Ignored model docs.

        Ignored model detail.
        """

        __docs__ = """Explicit model docs.

        Explicit model detail.
        """
        __tablename__ = "docstring_docs_override_models"
        id: int

    _StackBase = Stack(_Model)

    class _Stack(_StackBase):
        """Ignored stack docs.

        Ignored stack detail.
        """

        __docs__ = """Explicit stack docs.

        Explicit stack detail.
        """

    assert class_doc_payload(_Model) == {
        "summary": "Explicit model docs.",
        "description": "Explicit model detail.",
    }
    assert class_doc_payload(_Stack) == {
        "summary": "Explicit stack docs.",
        "description": "Explicit stack detail.",
    }


def test_class_doc_payload_uses_mapping_docs_override_without_docstring_fallback():
    class _Model(BaseModel):
        """Ignored model docs.

        Ignored model detail.
        """

        __docs__ = {"summary": "Mapped model docs."}
        __tablename__ = "docstring_docs_mapping_override_models"
        id: int

    assert class_doc_payload(_Model) == {
        "summary": "Mapped model docs.",
        "description": "",
    }


def test_class_doc_payload_respects_empty_docs_override():
    class _Model(BaseModel):
        """Ignored model docs."""

        __docs__ = ""
        __tablename__ = "docstring_docs_empty_override_models"
        id: int

    assert class_doc_payload(_Model) == {"summary": "", "description": ""}


def test_class_doc_payload_rejects_invalid_docs_override():
    class _Model(BaseModel):
        __docs__ = ["bad"]
        __tablename__ = "docstring_docs_invalid_override_models"
        id: int

    try:
        class_doc_payload(_Model)
    except TypeError as exc:
        assert "__docs__ must be a string or mapping" in str(exc)
    else:
        raise AssertionError("invalid __docs__ payload should fail")
