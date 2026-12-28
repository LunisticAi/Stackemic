# `stackemic.core.schema`

Database-neutral schema metadata helpers used by runtime planning, docs, and client export.

This package owns structural field metadata and persisted-model graph collection. It does not
create engines, inspect live databases, or execute DDL. Those operations belong to the active
`stackemic.databases` adapter and its `SchemaAdapter` implementation.
