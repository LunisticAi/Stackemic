from pathlib import Path

from stackemic.tooling.analysis.rules_constellation import check_constellation_templates
from stackemic.tooling.analysis.source_index import index_source

SOURCE = """\
from stackemic import Model, Constellation

class Bad(Constellation):
    __tablename__ = "{tenant}_{primary}"
    __route__ = "x"
    id: int
"""


def test_constellation_template_validation() -> None:
    facts = index_source(Path("/tmp/c.py"), SOURCE)
    codes = {d.code for d in check_constellation_templates(facts)}
    assert "STACKEMIC_CONSTELLATION_TEMPLATE_UNKNOWN" in codes
