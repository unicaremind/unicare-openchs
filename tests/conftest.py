"""Pytest collection guard for optional local NHSA workbook audit fixtures.

Third-party official NHSA DRG/DIP workbooks and the derived
``docs/rule-analysis/audit/rows.jsonl`` artifact are not distributed in the
public open-source repository (see ``NOTICE``). When that local audit fixture
is absent, test modules that depend on it are skipped cleanly at collection
time while all standalone engine, schema, contract, and HTTP tests run.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_AUDIT_ROWS = _ROOT / "docs" / "rule-analysis" / "audit" / "rows.jsonl"
_LOCAL_FIXTURE_MARKERS = (
    "docs/rule-analysis/audit/rows.jsonl",
    "audit/rows.jsonl",
    "304d49bda67940e89dd9e401b01ae672.xlsx",
    "e8b3d9e98f0a43b0823fe5d31758c891.xlsx",
    "test_source_inventory_matches_saved_official_workbooks",
)


def pytest_ignore_collect(collection_path: Path, config) -> bool:  # noqa: ARG001
    if _AUDIT_ROWS.exists():
        return False
    if collection_path.suffix != ".py" or collection_path.name == "conftest.py":
        return False
    if collection_path.name == "test_rule_audit.py":
        return True
    try:
        text = collection_path.read_text(encoding="utf-8")
    except OSError:
        return False
    return any(marker in text for marker in _LOCAL_FIXTURE_MARKERS)
