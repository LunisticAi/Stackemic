# `stackemic.tooling.freeze`

Offline schema artifact loading helpers.

## Who should use this
Use freeze artifacts as explicit inputs to offline schema validation. Runtime mode accepts only
`auto`, `dev`, and `prod`; freeze artifacts do not select runtime behavior.

## What this module provides
- `load_freeze(path=None)` artifact loading
- `model_entry_for(...)` and `required_columns_from_entry(...)`

## DX flow
1. Generate a freeze artifact during CI or build.
2. Run `stackemic validate` against the explicit artifact and database.
3. Start the application with `mode="prod"` and `SchemaManagementConfig(mode="verify")`.

## Example
```python
from stackemic.tooling.freeze import load_freeze

artifact = load_freeze("stackemic.freeze.json")
print("models loaded", len(artifact.get("models", [])))
```

## Production checklist
- Version artifacts with app releases.
- Pass the artifact path explicitly in automation.
- Regenerate artifact whenever model metadata changes.
