# Redaction

Owns credential discovery, log redaction, output routers, shared redaction state, and request scopes.

The process log-record factory redacts active credentials when a record is
created. Text messages are redacted as text. Structured messages, such as
structlog event dicts, keep their type: values are redacted in place, and a leaf
object is replaced by its redacted `repr` only when its rendering contains a
credential. `redact_rendered_log` redacts text that renderers produce later and
is the last processor of Stackemic's structlog `ProcessorFormatter`.
