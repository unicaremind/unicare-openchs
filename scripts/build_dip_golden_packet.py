"""Build an independent DIP golden-case intake packet from XLSX sources.

This tool extracts de-identified case inputs only. It never invents DIP
groups, expected outcomes, reviewers, or approvals. Every row remains pending
independent review until an authorized reviewer supplies the expected result.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from build_gold_std_self_labels import build


def build_packet(inputs: list[Path]) -> dict:
    source = build(inputs)
    records = []
    for item in source['records']:
        records.append({
            'id': item['id'],
            'case': item['case'],
            'source': item['source'],
            'review_status': 'pending_independent_review',
            'expected': None,
            'reviewer': None,
            'reviewed_at': None,
            'semantic_basis': None,
        })
    cases_bytes = ''.join(json.dumps(row, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')) + '\n' for row in records).encode()
    return {
        'format_version': 'dip-independent-golden-intake-1',
        'system': 'DIP',
        'status': 'pending_independent_review',
        'production_ready': False,
        'independent_golden_cases': 0,
        'candidate_cases': len(records),
        'cases_sha256': hashlib.sha256(cases_bytes).hexdigest(),
        'sources': source['sources'],
        'records': records,
        'limitations': [
            'Expected DIP outcomes are intentionally absent.',
            'Source workbooks do not constitute independent clinical adjudication.',
            'No reviewer, semantic approval, license, or release authorization is implied.',
        ],
    }


def write_packet(output: Path, inputs: list[Path]) -> dict:
    packet = build_packet(inputs)
    output.mkdir(parents=True, exist_ok=True)
    records = packet.pop('records')
    lines = ''.join(json.dumps(row, ensure_ascii=False, sort_keys=True,
                               separators=(',', ':')) + '\n' for row in records)
    (output / 'golden-cases.jsonl').write_text(lines, encoding='utf-8')
    packet['cases_sha256'] = hashlib.sha256(lines.encode()).hexdigest()
    (output / 'packet.json').write_text(json.dumps(packet, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return packet


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    parser.add_argument('inputs', nargs='+', type=Path)
    args = parser.parse_args()
    packet = write_packet(args.output, args.inputs)
    print(json.dumps({key: packet[key] for key in ('candidate_cases', 'independent_golden_cases', 'cases_sha256')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
