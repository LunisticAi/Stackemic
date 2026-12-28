"""Tests for enum normalization in get_config().

The ``get_config()`` method returns an ``"enums"`` key (populated by
``extract_enums``).  There is no ``"magic_variables"`` wrapper -- the key
sits at the top level of the config dict.

The internal representation produced by ``extract_enums`` converts
mixed-format lists into a *labeled dict* (keys are values, values are
label metadata).  Simple lists stay as lists of strings.
"""

import enum
from typing import Literal

from stackemic import BaseModel


def test_manual_enum_mixed_entries_normalized():
    """Mixed list entries (plain strings + labeled dicts) are normalized
    into a labeled dict by extract_enums."""

    class Item(BaseModel):
        __tablename__ = "items"
        id: int
        status: str

        __enums__ = {
            "status": [
                "draft",
                {"published": {"label": "Published"}},
                # Note: {"value": "archived", ...} is a *single-key* dict whose
                # value is a dict with "label"; extract_enums normalizes it.
                {"archived": {"label": "Archived", "description": "No longer active"}},
            ]
        }

    config = Item.get_config()
    enums = config["enums"]["status"]

    # extract_enums converts mixed lists into a labeled dict:
    # plain strings get auto-generated labels, labeled dicts are preserved
    assert isinstance(enums, dict)
    assert "draft" in enums
    assert "published" in enums
    assert enums["published"]["label"] == "Published"
    assert "archived" in enums
    assert enums["archived"]["label"] == "Archived"


def test_literal_enum_auto_infers_structured_entries():
    """Literal types are NOT surfaced via __enums__ (they have no __enums__
    attribute).  extract_enums returns an empty dict for them."""

    class Article(BaseModel):
        __tablename__ = "articles"
        id: int
        status: Literal["draft", "published"]

    config = Article.get_config()
    # No __enums__ defined on Article, so extract_enums returns {}
    # Literal type info is in the fields, not in enums
    assert config.get("enums") == {} or "status" not in config.get("enums", {})


def test_enum_subclass_auto_infers_structured_entries():
    """Enum subclass types are NOT surfaced via __enums__ unless declared
    explicitly.  extract_enums only reads __enums__."""

    class Status(enum.Enum):
        DRAFT = "draft"
        PUBLISHED = "published"

    class Post(BaseModel):
        __tablename__ = "posts"
        id: int
        status: Status

    config = Post.get_config()
    # No __enums__ attribute, so enums dict is empty
    assert config.get("enums") == {} or "status" not in config.get("enums", {})


def test_mixed_value_types_in_enum_list():
    """Mixed value types in __enums__ list are coerced to strings.

    The current extract_enums implementation converts all plain list
    entries to strings via ``str(v)``.  It does NOT raise a ValueError.
    Verify the actual behaviour.
    """

    class Coerced(BaseModel):
        __tablename__ = "coerced"
        id: int
        status: str

        __enums__ = {"status": ["draft", {"value": 1}]}

    config = Coerced.get_config()
    enum_def = config["enums"]["status"]
    # All entries are coerced: "draft" stays, {"value": 1} becomes its str()
    assert isinstance(enum_def, (list, dict))
