"""Zero-workbook quickstart for OpenCHS (synthetic DIP 3.0 research grouping).

Builds a minimal hash-bound synthetic DIP rule package in a temporary directory
and executes a deterministic research-mode grouping request with zero external
workbooks or services.

Run from the repository root:
    PYTHONPATH=scripts python examples/quickstart.py
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from artifact_hash import artifact_hash
from openchs_http import OpenCHSService


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        pkg_dir = Path(directory)
        profile = {
            "profile_id": "synthetic.dip",
            "system": "DIP",
            "version": "3.0",
            "dictionary_match": "exact",
            "count_mode": "unique_codes",
            "unknown_policy": "block",
            "default_rule_policy": "explicit_last",
            "entry_policy": "ordered_first_match",
            "procedure_views": ["original"],
            "phases": ["dip"],
            "coverage_edges": [],
            "fact_providers": [],
            "evidence": ["synthetic"],
            "status": "draft",
        }
        (pkg_dir / "semantic-profile.json").write_text(json.dumps(profile), encoding="utf-8")

        rule = json.loads((ROOT / "tests/fixtures/synthetic-ir.json").read_text(encoding="utf-8"))
        rule.update(
            id="r1",
            system="DIP",
            phase="dip",
            parent=None,
            when={"op": "literal", "value": True},
        )
        (pkg_dir / "rules.jsonl").write_text(json.dumps(rule) + "\n", encoding="utf-8")

        manifest = json.loads((ROOT / "tests/fixtures/draft-package.json").read_text(encoding="utf-8"))
        manifest.update(
            {
                "semantic_profile": "synthetic.dip",
                "code_dictionary_systems": {"diagnosis": "synthetic", "procedure": "synthetic"},
                "code_dictionary_versions": {"diagnosis": "test", "procedure": "test"},
            }
        )
        (pkg_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        manifest["artifact_hash"] = artifact_hash(pkg_dir)
        (pkg_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        service = OpenCHSService(pkg_dir)
        response = service.handle(
            {
                "system": "DIP",
                "package_revision": manifest["package_revision"],
                "artifact_hash": manifest["artifact_hash"],
                "dictionary_systems": manifest["code_dictionary_systems"],
                "dictionary_versions": manifest["code_dictionary_versions"],
                "case": {
                    "principal_diagnosis": "A09.0",
                    "diagnosis_code_system": "synthetic",
                    "diagnosis_code_system_version": "test",
                    "procedure_code_system": "synthetic",
                    "procedure_code_system_version": "test",
                },
                "mode": "research",
                "trace_limit": 10,
            }
        )
        print(json.dumps(response, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
