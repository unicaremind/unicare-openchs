"""Approve one semantic decision only when review evidence is complete."""
import argparse, json
from pathlib import Path
from jsonschema import Draft202012Validator
ROOT=Path(__file__).resolve().parents[1]
def approve(path, decision_id, interpretation, evidence, reviewer, cases):
    p=Path(path)
    if not p.is_file():
        raise ValueError('decision file not found: ' + str(p.resolve()))
    data=json.loads(p.read_text(encoding='utf-8'))
    if not isinstance(data, list):
        raise ValueError('decision file must contain a JSON array')
    found=False
    for d in data:
        if d.get('decision_id')==decision_id:
            d.update(status='approved',interpretation=interpretation,evidence=evidence,reviewer=reviewer,verification_cases=cases); found=True
    if not found: raise ValueError('decision not found: '+decision_id)
    schema=json.loads((ROOT/'schemas/semantic-decision.schema.json').read_text())
    errors=[e.message for d in data for e in Draft202012Validator(schema).iter_errors(d)]
    if errors: raise ValueError('invalid decision approval: '+errors[0])
    p.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file')
    parser.add_argument('decision_id', nargs='?')
    parser.add_argument('--list', action='store_true', help='Show the first 20 decisions without modifying them')
    parser.add_argument('--interpretation')
    parser.add_argument('--evidence', action='append')
    parser.add_argument('--reviewer')
    parser.add_argument('--case', dest='cases', action='append')
    args = parser.parse_args()
    try:
        if args.list:
            data = json.loads(Path(args.file).read_text(encoding='utf-8'))
            for item in data[:20]:
                print(json.dumps({k: item.get(k) for k in ('decision_id', 'status', 'code', 'sheet', 'cells')}, ensure_ascii=False))
        else:
            if not all((args.decision_id, args.interpretation, args.evidence, args.reviewer, args.cases)):
                parser.error('approval requires decision_id, --interpretation, --evidence, --reviewer and --case')
            approve(args.file, args.decision_id, args.interpretation, args.evidence, args.reviewer, args.cases)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
