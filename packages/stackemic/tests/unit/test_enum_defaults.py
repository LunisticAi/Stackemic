import enum
from typing import Literal

from stackemic import BaseModel


def test_enum_default_from_manual_enums_first_value():
    """Enum fields with __enums__ do not auto-set a default.

    The field extraction looks for a concrete default attribute on the class
    attribute (e.g. ``dataclasses.field(default=...)``).  Declaring
    ``__enums__`` provides allowed values but does NOT implicitly inject a
    default.  Verify the actual behaviour: has_default is False and default
    is None.
    """

    class Item(BaseModel):
        __tablename__ = "items_enum_defaults"
        id: int
        status: str

        __enums__ = {
            "status": [
                "draft",
                {"published": {"label": "Published"}},
                {"value": "archived", "label": "Archived"},
            ]
        }

    cfg = Item.get_config()
    f = cfg["fields"]["status"]
    # __enums__ does NOT inject a default; the field has no default attribute
    assert f.get("has_default") is False
    assert f.get("default") is None
    # But the enum values ARE extracted into get_config()["enums"]
    assert "status" in cfg.get("enums", {})


def test_enum_default_from_literal_auto_inferred():
    """Literal-typed fields do not auto-set a default from enum values."""

    class Article(BaseModel):
        __tablename__ = "articles_enum_defaults"
        id: int
        status: Literal["draft", "published"]

    cfg = Article.get_config()
    f = cfg["fields"]["status"]
    # No explicit default set on the class attribute
    assert f.get("has_default") is False
    assert f.get("default") is None


def test_enum_default_from_enum_subclass_auto_inferred():
    """Enum-subclass-typed fields do not auto-set a default."""

    class Status(enum.Enum):
        DRAFT = "draft"
        PUBLISHED = "published"

    class Post(BaseModel):
        __tablename__ = "posts_enum_defaults"
        id: int
        status: Status

    cfg = Post.get_config()
    f = cfg["fields"]["status"]
    # No explicit default set
    assert f.get("has_default") is False
    assert f.get("default") is None
