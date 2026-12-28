from pathlib import Path


def test_editor_support_docs_contract() -> None:
    root = Path(__file__).resolve().parents[4]
    doc = (root / "docs" / "user" / "06-capabilities" / "13-developer-tools.md").read_text(
        encoding="utf-8"
    )
    for token in [
        "stackemic-lsp",
        "stackemic.stackemic",
        "method contracts",
        "STACKEMIC_METHOD_EXTERNAL_PARAM_ANY_FORBIDDEN",
        "Field-backed endpoint parameters",
        "stackemic.metadata.module",
    ]:
        assert token in doc
    for bad in [
        "stackemic.project.json",
        "validate-live",
        "/_stackemic/runtime",
        "runtimeResolve.enabled",
        "STACKEMIC_METHOD_MODE_UNSUPPORTED",
        "explicit variant overrides",
    ]:
        assert bad not in doc
