"""Tests for model augmentation overwrite warnings."""

from __future__ import annotations

import warnings

import pytest
from stackemic import BaseModel
from stackemic.plugins.sdk.contribution import ModelAugmentation


def _overwrite_status(model_class: type) -> type:
    model_class.status = "updated"
    return model_class


def _add_marker(model_class: type) -> type:
    model_class.extra_marker = True
    return model_class


def test_model_augmentation_overwrite_emits_warning():
    class WarningModel(BaseModel):
        __tablename__ = "model_plugin_warning_table"
        status = "initial"

    augmentation = ModelAugmentation(name="overwrite_status", apply=_overwrite_status)
    with pytest.warns(
        UserWarning,
        match="plugin 'overwrite_status' overwrote existing attribute 'status'",
    ):
        WarningModel.apply_model_augmentations((augmentation,))


def test_model_augmentation_add_only_does_not_emit_overwrite_warning():
    class AddOnlyModel(BaseModel):
        __tablename__ = "model_plugin_add_only_table"
        status = "initial"

    augmentation = ModelAugmentation(name="add_only", apply=_add_marker)
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        AddOnlyModel.apply_model_augmentations((augmentation,))

    warning_messages = [str(item.message) for item in recorded]
    assert not any("overwrote existing attribute" in message for message in warning_messages)
