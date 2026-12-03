"""Validate ICD-11 hierarchy decisions against a pending candidate edge list."""
import argparse
import json
from pathlib import Path
from jsonschema import Draft202012Validator
from init_icd11_decisions import init_decisions

SCHEMA = json.loads((Path(__file__).resolve().parents[1] / 'schemas/icd11-hierarchy-decision.schema.json').read_text())
VALIDATOR = Draft202012Validator(SCHEMA)


def validate(candidates, decisions, source_sha256, *, max_batch=500):
    allowed = {(e['parent'], e['child'], e['source_coordinates']): e for e in candidates}
    expected = {(d['parent'], d['child'], d['source_coordinates']): d['batch_id']
                for d in init_decisions(candidates, source_sha256, max_batch=max_batch)}
    seen = set(); records = []
    for decision in decisions:
        error = next(VALIDATOR.iter_errors(decision), None)
        if error:
            records.append({'status': 'invalid', 'error': error.message}); continue
        key = (decision['parent'], decision['child'], decision['source_coordinates'])
        if decision['source_sha256'] != source_sha256:
            records.append({'status': 'invalid', 'error': 'SOURCE_HASH_MISMATCH'}); continue
        if key not in allowed:
            records.append({'status': 'invalid', 'error': 'UNKNOWN_CANDIDATE_EDGE'}); continue
        if decision['batch_id'] != expected[key]:
            records.append({'status': 'invalid', 'error': 'BATCH_BINDING_MISMATCH'}); continue
        if key in seen:
            records.append({'status': 'invalid', 'error': 'DUPLICATE_DECISION'}); continue
        seen.add(key)
        if decision.get('basis') and decision['basis'] != allowed[key].get('basis'):
            records.append({'status': 'invalid', 'error': 'CANDIDATE_BASIS_MISMATCH'}); continue
        records.append({'status': decision['status'], 'parent': decision['parent'], 'child': decision['child']})
    return {'complete': True, 'production_ready': False, 'executable': False,
            'counts': {status: sum(r['status'] == status for r in records)
                       for status in ('pending', 'approved', 'rejected', 'needs_evidence', 'invalid')},
            'records': records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidates'); parser.add_argument('decisions'); parser.add_argument('source_sha256')
    parser.add_argument('--max-batch', type=int, default=500)
    args = parser.parse_args()
    candidates = [json.loads(line) for line in Path(args.candidates).read_text().splitlines() if line.strip()]
    decisions = [json.loads(line) for line in Path(args.decisions).read_text().splitlines() if line.strip()]
    print(json.dumps(validate(candidates, decisions, args.source_sha256, max_batch=args.max_batch), ensure_ascii=False, sort_keys=True))


if __name__ == '__main__': main()
