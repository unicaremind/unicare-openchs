"""Keep UniCare-only integration code fenced off from the community engine.

The manifest in deploy/unicare-integration-manifest.json lists every script
and test that imports or drives unicare-os. This test fails when:
- a script or test outside the manifest starts importing unicare-os code;
- an engine script starts depending on a manifest script;
- a manifest script would be shipped in the API image.
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "deploy/unicare-integration-manifest.json").read_text())
OS_IMPORT = re.compile(r"^\s*(?:from|import)\s+(?:domain|unicare_sdk|unicare_kernel|kernel|app)\b", re.M)


def _python_files(folder):
    return sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / folder).glob("*.py"))


class UnicareIntegrationBoundaryTest(unittest.TestCase):
    def test_manifest_entries_exist(self):
        for path in MANIFEST["scripts"] + MANIFEST["tests"] + MANIFEST["ci"]:
            self.assertTrue((ROOT / path).is_file(), path)

    def test_only_manifest_files_import_unicare_os(self):
        allowed = set(MANIFEST["scripts"]) | set(MANIFEST["tests"])
        offenders = [
            path for path in _python_files("scripts") + _python_files("tests") + _python_files("deploy")
            if path not in allowed and OS_IMPORT.search((ROOT / path).read_text(encoding="utf-8"))
        ]
        self.assertEqual(offenders, [], "add to the manifest only if it is UniCare-only; engine code must stay os-free")

    def test_engine_scripts_do_not_depend_on_integration_scripts(self):
        names = [Path(p).stem for p in MANIFEST["scripts"]]
        pattern = re.compile(r"\b(?:%s)\b" % "|".join(map(re.escape, names)))
        engine = [p for p in _python_files("scripts") + ["deploy/api_entrypoint.py"] if p not in MANIFEST["scripts"]]
        offenders = [p for p in engine if pattern.search((ROOT / p).read_text(encoding="utf-8"))]
        self.assertEqual(offenders, [])

    def test_api_image_excludes_integration_scripts(self):
        lines = [l.strip() for l in (ROOT / ".dockerignore").read_text().splitlines()]
        for path in MANIFEST["scripts"]:
            self.assertIn(path, lines, path)
            # a later negation would re-include it
            self.assertNotIn("!" + path, lines[lines.index(path):], path)
        self.assertLess(lines.index("!scripts/*.py"), min(lines.index(p) for p in MANIFEST["scripts"]))


if __name__ == "__main__":
    unittest.main()
