# Stackemic Language Server

Language-server support for Stackemic Python applications.

```bash
pip install stackemic-lsp
```

The package exposes the `stackemic-lsp` command and provides Stackemic-aware
diagnostics, completions, hovers, document/workspace symbols, inlay hints,
semantic tokens, code actions, and editor metadata.

The server uses exact full-document synchronization. LSP UTF-16 positions are
converted at the protocol boundary; Python analyzer ranges remain UTF-8 byte
coordinates. Definition, reference, and signature-help capabilities are not
advertised because Stackemic does not yet provide correct cross-file or
call-site implementations for them.

`stackemic.showMetadataSnapshot` returns the full canonical metadata snapshot.
`stackemic.showStackemicConfig` returns only its configuration. Metadata refresh
reanalyzes all open documents, republishes diagnostics, and refreshes semantic
tokens and inlay hints.

Project documentation: <https://github.com/LunisticAi/Stackemic/tree/main/docs>
