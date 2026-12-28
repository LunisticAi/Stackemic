"""Verify plugin model augmentation is owned by runtime/plugins/*, not Stackemic."""

from __future__ import annotations

from stackemic.runtime.plugins import model_augmentation as _ma
from stackemic.runtime.stackemic import Stackemic


class TestModelAugmentationModule:
    def test_global_model_plugins_sentinel(self):
        assert _ma.GLOBAL_MODEL_PLUGINS is not None

    def test_resolve_plugin_state_importable(self):
        assert callable(_ma.resolve_plugin_state)

    def test_resolve_model_plugins_importable(self):
        assert callable(_ma.resolve_model_plugins)

    def test_apply_model_plugins_importable(self):
        assert callable(_ma.apply_model_plugins)

    def test_build_stack_model_augmentations_importable(self):
        assert callable(_ma.build_stack_model_augmentations)


class TestStackemicRemovedMethods:
    """Confirm extracted private methods no longer exist on Stackemic."""

    _REMOVED = [
        "_resolve_plugins",
        "_resolve_model_plugins",
        "_apply_model_plugins",
        "_build_stack_model_augmentations",
    ]

    def test_removed_methods_no_longer_on_stackemic(self):
        for name in self._REMOVED:
            assert not hasattr(Stackemic, name), f"Stackemic still has removed method '{name}'"

    def test_removed_constants(self):
        assert not hasattr(Stackemic, "_APP_SCOPE")
        assert not hasattr(Stackemic, "_GLOBAL_MODEL_PLUGINS")

    def test_register_still_present(self):
        assert hasattr(Stackemic, "_register")
        assert callable(Stackemic._register)


class TestPluginNormalizationDelegation:
    def test_resolve_plugin_state_delegates(self):
        from stackemic.runtime.boot.config.plugins import resolve_plugin_state

        assert callable(resolve_plugin_state)
