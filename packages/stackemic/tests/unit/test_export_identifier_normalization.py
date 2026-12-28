from stackemic.runtime.codegen.artifacts.client_generation.export.endpoints import (
    normalize_identifier,
)


def test_normalize_identifier_preserves_existing_camel_case_boundaries() -> None:
    assert normalize_identifier("MemoryIngestion") == "MemoryIngestion"
    assert normalize_identifier("MemoryPromptContext") == "MemoryPromptContext"
    assert normalize_identifier("APIClient") == "APIClient"


def test_normalize_identifier_builds_pascal_case_from_delimited_names() -> None:
    assert normalize_identifier("memory_ingestion") == "MemoryIngestion"
    assert normalize_identifier("memory prompt-context") == "MemoryPromptContext"
    assert normalize_identifier("123 export") == "Model123Export"
