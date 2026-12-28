"""Tests for enum extraction functionality."""

from enum import Enum

from stackemic.core.models.enums import extract_enums, get_enum_values, validate_enum_value


class TestExtractEnums:
    """Test enum extraction from model classes."""

    def test_extract_list_format(self):
        """Simple list format should be extracted."""

        class Model:
            __enums__ = {"status": ["pending", "active", "completed"]}

        enums = extract_enums(Model)
        assert enums["status"] == ["pending", "active", "completed"]

    def test_extract_enum_class_format(self):
        """Enum class format should extract values."""

        class StatusEnum(Enum):
            PENDING = "pending"
            ACTIVE = "active"

        class Model:
            __enums__ = {"status": StatusEnum}

        enums = extract_enums(Model)
        assert "pending" in enums["status"]
        assert "active" in enums["status"]

    def test_extract_labeled_dict_format(self):
        """Labeled dict format (AGENTS.md) should preserve structure."""

        class Model:
            __enums__ = {
                "status": {
                    "pending": {"label": "Pending"},
                    "active": {"label": "Active", "description": "Item is active"},
                    "completed": {"label": "Completed"},
                }
            }

        enums = extract_enums(Model)
        assert isinstance(enums["status"], dict)
        assert enums["status"]["pending"]["label"] == "Pending"
        assert enums["status"]["active"]["description"] == "Item is active"

    def test_extract_regular_dict_format(self):
        """Regular dict (no label keys) should extract keys."""

        class Model:
            __enums__ = {"status": {"pending": 1, "active": 2}}

        enums = extract_enums(Model)
        assert enums["status"] == ["pending", "active"]

    def test_extract_empty_enums(self):
        """No __enums__ should return empty dict."""

        class Model:
            pass

        enums = extract_enums(Model)
        assert enums == {}

    def test_extract_multiple_enums(self):
        """Multiple enum fields should all be extracted."""

        class Model:
            __enums__ = {
                "status": ["pending", "active"],
                "priority": ["low", "medium", "high"],
            }

        enums = extract_enums(Model)
        assert len(enums) == 2
        assert "status" in enums
        assert "priority" in enums

    def test_extract_list_with_dict_format(self):
        """AGENTS.md mixed format: list with labeled dict entries."""

        class Model:
            __enums__ = {
                "status": [
                    "draft",
                    {"published": {"label": "Published"}},
                    {"archived": {"label": "Archived", "description": "No longer active"}},
                ]
            }

        enums = extract_enums(Model)
        # Should convert to unified labeled dict format
        assert isinstance(enums["status"], dict)
        assert "draft" in enums["status"]
        assert "published" in enums["status"]
        assert "archived" in enums["status"]
        # Plain strings get auto-generated labels
        assert enums["status"]["draft"]["label"] == "Draft"
        # Labeled entries preserve their metadata
        assert enums["status"]["published"]["label"] == "Published"
        assert enums["status"]["archived"]["description"] == "No longer active"

    def test_extract_list_with_dict_preserves_order(self):
        """List-with-dict should preserve insertion order."""

        class Model:
            __enums__ = {"priority": ["low", {"medium": {"label": "Medium"}}, "high"]}

        enums = extract_enums(Model)
        keys = list(enums["priority"].keys())
        assert keys == ["low", "medium", "high"]


class TestGetEnumValues:
    """Test get_enum_values utility function."""

    def test_get_values_from_list(self):
        """Should return list as-is."""
        values = get_enum_values(["a", "b", "c"])
        assert values == ["a", "b", "c"]

    def test_get_values_from_labeled_dict(self):
        """Should extract keys from labeled dict."""
        values = get_enum_values(
            {
                "pending": {"label": "Pending"},
                "active": {"label": "Active"},
            }
        )
        assert "pending" in values
        assert "active" in values

    def test_get_values_from_empty(self):
        """Should return empty list for empty input."""
        values = get_enum_values([])
        assert values == []

    def test_get_values_from_list_with_dict(self):
        """Should extract keys from list-with-dict format."""
        values = get_enum_values(["draft", {"published": {"label": "Published"}}, "archived"])
        assert values == ["draft", "published", "archived"]


class TestValidateEnumValue:
    """Test enum value validation."""

    def test_validate_valid_value_list(self):
        """Valid value in list format should pass."""
        enums = {"status": ["pending", "active"]}
        assert validate_enum_value("status", "pending", enums) is True

    def test_validate_invalid_value_list(self):
        """Invalid value in list format should fail."""
        enums = {"status": ["pending", "active"]}
        assert validate_enum_value("status", "invalid", enums) is False

    def test_validate_valid_value_labeled_dict(self):
        """Valid value in labeled dict format should pass."""
        enums = {
            "status": {
                "pending": {"label": "Pending"},
                "active": {"label": "Active"},
            }
        }
        assert validate_enum_value("status", "pending", enums) is True

    def test_validate_non_enum_field(self):
        """Non-enum field should always pass."""
        enums = {"status": ["pending", "active"]}
        assert validate_enum_value("name", "anything", enums) is True
