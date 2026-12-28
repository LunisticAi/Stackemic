# `stackemic.runtime.plugins`

Runtime plugin helper package.

## Ownership

- `model_augmentation.py` resolves and applies app and stack model augmentations.
- `runtime_state.py` binds plugin-provided runtime context services.

This package owns internal runtime plugin wiring. Public plugin SDK types remain
under `stackemic.plugins.sdk`.
