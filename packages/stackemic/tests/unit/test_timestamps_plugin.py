"""Tests for timestamp model plugin behavior."""

from __future__ import annotations

from datetime import datetime
from typing import get_type_hints

import pytest
from stackemic import BaseModel, Stack, Stackemic
from stackemic.plugins.sdk.contribution import ModelAugmentation
from stackemic.plugins.timestamps import Timestamps
from stackemic.tooling.testing.helpers import testing_database_for


class TestTimestamps:
    def test_instance_owned_now_func_is_isolated(self):
        fixed_time = datetime(2026, 1, 1, 12, 0, 0)

        def custom_now():
            return fixed_time

        plugin_a = Timestamps(now_func=custom_now)
        plugin_b = Timestamps()

        assert plugin_a.now_func() == fixed_time
        assert plugin_b.now_func() != fixed_time

    def test_model_plugin_declaration_adds_columns(self):
        class TimestampedModel(BaseModel):
            __tablename__ = "timestamped_plugin_model"
            name: str

        TimestampedModel.apply_model_augmentations(
            (ModelAugmentation(name="timestamps", apply=Timestamps()._apply_to_model),)
        )

        assert hasattr(TimestampedModel, "created_at")
        assert hasattr(TimestampedModel, "updated_at")
        assert hasattr(TimestampedModel, "_timestamps_plugin")
        assert TimestampedModel._timestamps_plugin is True

    def test_global_plugins_apply_to_model(self):
        class WildcardTimestampedModel(BaseModel):
            __tablename__ = "wildcard_timestamped_model"
            name: str

        WildcardTimestampedModel.apply_model_augmentations(
            (ModelAugmentation(name="timestamps", apply=Timestamps()._apply_to_model),)
        )

        assert hasattr(WildcardTimestampedModel, "created_at")
        assert hasattr(WildcardTimestampedModel, "updated_at")
        assert hasattr(WildcardTimestampedModel, "_timestamps_plugin")
        assert WildcardTimestampedModel._timestamps_plugin is True

    def test_global_plugins_apply_in_another_model(self):
        class WildcardModel(BaseModel):
            __tablename__ = "wildcard_model_plugin"
            name: str

        WildcardModel.apply_model_augmentations(
            (ModelAugmentation(name="timestamps", apply=Timestamps()._apply_to_model),)
        )

        assert hasattr(WildcardModel, "created_at")
        assert hasattr(WildcardModel, "updated_at")
        assert hasattr(WildcardModel, "_timestamps_plugin")

    def test_plugin_declared_in_model_bases_is_not_supported(self):
        with pytest.raises(TypeError, match="name"):

            class InheritedTimestampedModel(BaseModel, Timestamps):
                __tablename__ = "inherited_timestamped_model"
                name: str

    def test_get_timestamp_columns(self):
        columns = Timestamps.get_timestamp_columns()
        assert columns == {"created_at": "datetime", "updated_at": "datetime"}

    def test_removed_model_plugins_constructor_arg_fails_fast(self):
        class InvalidKeyModel(BaseModel):
            __tablename__ = "invalid_key_model_plugin_model"
            name: str

        with pytest.raises(TypeError, match="model_plugins has been removed"):
            Stackemic(
                "invalid-model-plugin-key",
                stacks=[Stack(InvalidKeyModel)],
                model_plugins={InvalidKeyModel: [Timestamps]},  # type: ignore[call-arg]
                database=testing_database_for([InvalidKeyModel]),
            )

    def test_legacy_magic_model_plugins_fails_fast(self):
        with pytest.raises(TypeError, match="removed `__model_plugins__`"):

            class LegacyPluginModel(BaseModel):
                __tablename__ = "legacy_plugin_timestamp_model"
                __model_plugins__ = [Timestamps]
                name: str

    def test_signature_model_plugins_kwarg_fails_fast(self):
        with pytest.raises(TypeError, match="removed model declaration via `model_plugins`"):

            class SignaturePluginModel(BaseModel, model_plugins=[Timestamps]):  # type: ignore[misc]
                __tablename__ = "signature_plugin_timestamp_model"
                name: str

    def test_existing_columns_not_overwritten(self):
        class PredefinedTimestampModel(BaseModel):
            __tablename__ = "predefined_timestamp_model"
            id: int
            name: str
            created_at: str

        def custom_now():
            return datetime(2026, 1, 1, 12, 0, 0)

        plugin = Timestamps(now_func=custom_now)
        plugin._apply_to_model(PredefinedTimestampModel)

        assert PredefinedTimestampModel.__annotations__["created_at"] == "str"
        assert "updated_at" in get_type_hints(PredefinedTimestampModel)

    def test_existing_columns_not_overwritten_with_real_plugin(self):
        class ExistingTimestampModel(BaseModel):
            __tablename__ = "existing_timestamp_model"
            id: int
            name: str
            created_at: str

        Timestamps(now_func=lambda: datetime(2026, 1, 1, 12, 0, 0))._apply_to_model(
            ExistingTimestampModel
        )

        assert ExistingTimestampModel.__annotations__["created_at"] == "str"
        assert "updated_at" in get_type_hints(ExistingTimestampModel)

    def test_a_model_without_the_columns_gets_both_with_the_clock_of_the_plugin(self):
        class PlainModel:
            name: str

        now = datetime(2026, 1, 1, 12, 0, 0)
        assert Timestamps(now_func=lambda: now)._apply_to_model(PlainModel) is PlainModel

        hints = get_type_hints(PlainModel)
        assert hints == {"name": str, "created_at": datetime, "updated_at": datetime}
        assert PlainModel.created_at.default_factory() == now
        assert PlainModel.updated_at.default_factory() == now

    def test_a_model_with_an_unknown_annotation_keeps_its_own_column(self):
        class ForwardModel:
            created_at: NotImportedHere  # noqa: F821

        Timestamps()._apply_to_model(ForwardModel)

        assert ForwardModel.__annotations__["created_at"] == "NotImportedHere"
        assert not hasattr(ForwardModel, "created_at")
        assert ForwardModel.__annotations__["updated_at"] is datetime

    def test_a_subclass_of_the_plugin_is_refused(self):
        with pytest.raises(TypeError, match="not supported"):

            class Custom(Timestamps):
                pass
