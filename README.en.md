# OpenCHS

China Healthcare Payment Engine

OpenCHS is designed around independent CHS-DRG and DIP engines with a shared MedicalCase model, rule runtime, sets, versioning, compiler infrastructure, and explain traces. Initial target rule packages are CHS-DRG 3.0 and DIP 3.0.

The project provides research grouping engines, a standalone Python HTTP adapter, and a React / Next.js single-case research workbench. These implementations do not establish clinical correctness or production readiness.

- [Research frontend: setup and validation (Chinese)](frontend/README.md)

- [Technical design (Chinese)](docs/technical-design.md)
- [Workbook findings and design evidence (Chinese)](docs/rule-analysis/design-findings.md)
- [Implementation contract and milestones (Chinese)](docs/specs/grouper-implementation.md)
- [Complete workbook inventory](docs/rule-analysis/README.md)
- [Machine-readable inventory](docs/rule-analysis/inventory.json)

Reproduce the inventory and cell-level JSONL exports using Python 3 (standard library only):

```sh
python3 scripts/inspect_workbooks.py
python3 scripts/audit_rules.py
python3 scripts/profile_rules.py
```

All 16 sheets are extracted. Business semantics and execution priorities still require validation before releasing executable rule packages.
- Deployment boundary: `deploy/README.md` describes the community API + web distribution and the headless UniCareOS integration.
