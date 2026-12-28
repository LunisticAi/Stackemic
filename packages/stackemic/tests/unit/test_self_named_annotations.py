"""An endpoint can name the class that defines it, also without ``from __future__``."""

# This module must not import ``annotations`` from ``__future__``: the evaluation is the subject.

import sys

import pytest
from stackemic import POST, BaseModel, Stack

pytestmark = pytest.mark.skipif(
    sys.version_info < (3, 14), reason="Python evaluates annotations early before 3.14"
)


def test_a_return_annotation_can_name_its_own_class() -> None:
    class SelfNamed(Stack(BaseModel)):
        __tablename__ = "self_named_rows"
        title: str

        @POST(auth=False)
        def add(self, title: str) -> SelfNamed:  # noqa: F821
            return SelfNamed(title=title)

    assert SelfNamed.get_http_methods()["add"]["type_info"]["parameters"] == {"title": str}
