from __future__ import annotations

from pathlib import Path

from tools.complexity_budget import check_complexity_budgets, load_complexity_budgets


def test_reviewed_complexity_budgets_hold() -> None:
    root = Path(__file__).resolve().parents[4]
    budgets = load_complexity_budgets(root / "tools/complexity-budgets.json")

    assert check_complexity_budgets(root, budgets) == []
