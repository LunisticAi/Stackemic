from __future__ import annotations

from stackemic import GET, BaseModel, Stack
from stackemic.core.contracts.docs import class_doc_payload


class _DocModel(BaseModel):
    """Model docs summary.

    This is the description for model-level docs.
    """

    __tablename__ = "docstring_metadata_models"
    id: int

    @GET(summary="List items")
    def list_items(self):
        """List all items."""
        return []

    @GET
    def no_doc(self):
        """Fallback summary.

        Fallback description.
        """
        return []

    def get(self):
        """Root verb returns one item."""
        return []


def test_merge_docs_prefers_decorator_summary_and_falls_back_for_description() -> None:
    config = _DocModel.get_config()["http_methods"]["list_items"]["doc"]

    assert config["summary"] == "List items"
    assert config["description"] == ""


def test_merge_docs_uses_method_docstring_when_decorator_doc_missing() -> None:
    config = _DocModel.get_config()["http_methods"]["no_doc"]["doc"]

    assert config["summary"] == "Fallback summary."
    assert config["description"] == "Fallback description."


def test_merge_docs_root_verbs_use_method_docstring_fallback() -> None:
    config = _DocModel.get_config()["http_methods"]["get"]["doc"]

    assert config["summary"] == "Root verb returns one item."
    assert config["description"] == ""


def test_class_doc_payload_uses_class_docstring() -> None:
    payload = class_doc_payload(_DocModel)

    assert payload["summary"] == "Model docs summary."
    assert payload["description"] == "This is the description for model-level docs."


def test_stack_subclass_root_docs_use_docstring_normalization() -> None:
    Stacked = Stack(_DocModel)

    class _StackAPI(Stacked):
        """Stack docs for this API."""

        @GET
        def custom(self):
            """Custom endpoint summary.

            Custom endpoint description.
            """
            return []

    config = _StackAPI.get_config().routes
    route = next(route for route in config if route.method_name == "custom")
    docs = route.doc

    assert docs["summary"] == "Custom endpoint summary."
    assert docs["description"] == "Custom endpoint description."
    assert docs["summary"] is not None
    assert docs["description"] is not None
