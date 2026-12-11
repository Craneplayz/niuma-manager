"""Validate and score structured action pairs without a database, network or model."""
import argparse
import json
from pathlib import Path
import sys

from jsonschema import Draft202012Validator, FormatChecker

CONTRACTS = Path(__file__).resolve().parents[1] / 'contracts'
SCHEMA = json.loads((CONTRACTS / 'schemas/same-event-v0.1.schema.json').read_text(encoding='utf-8'))
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())
DEFAULT = CONTRACTS / 'examples/same-event-v01.json'


def unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f'duplicate JSON key: {key}')
        result[key] = value
    return result


def parse(text):
    data = json.loads(text, object_pairs_hook=unique_object)
    error = next(VALIDATOR.iter_errors(data), None)
    if error:
        raise ValueError(f'{error.json_path}: {error.message}')
    ids = set()
    for i, case in enumerate(data['cases']):
        if case['id'] in ids:
            raise ValueError(f'$.cases[{i}].id: duplicate id')
        ids.add(case['id'])
    return data['cases']


def score(cases, *, details=False):
    if __package__:
        from .same_event import compare
    else:
        from same_event import compare
    confusion = {key: dict(same=0, review=0, different=0) for key in ('same', 'different')}
    rows = []
    for case in cases:
        decision, reason = compare(case['left'], case['right'])
        confusion[case['expected']][decision] += 1
        if details:
            rows.append(dict(id=case['id'], expected=case['expected'], decision=decision, reason=reason))
    positive, negative = confusion['same'], confusion['different']
    p, n = sum(positive.values()), sum(negative.values())
    report = dict(total=p+n, positives=p, negatives=n, confusion=confusion)
    for name, count, denominator in (
        ('missed', positive['different'], p),
        ('false_merge', negative['same'], n),
        ('review', positive['review'] + negative['review'], p+n),
        ('auto_matched', positive['same'], p),
        ('not_auto_matched', p - positive['same'], p),
    ):
        report['false_merges' if name == 'false_merge' else name] = count
        report[name + '_rate'] = count / denominator if denominator else None
    if details:
        report['details'] = rows
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', nargs='?', default=str(DEFAULT))
    parser.add_argument('--validate-only', action='store_true')
    parser.add_argument('--details', action='store_true')
    parser.add_argument('--id-prefix', help='Score a subset after validating the whole file')
    args = parser.parse_args()
    try:
        cases = parse(sys.stdin.read() if args.path == '-' else Path(args.path).read_text(encoding='utf-8'))
        if args.id_prefix:
            cases = [case for case in cases if case['id'].startswith(args.id_prefix)]
            if not cases:
                raise ValueError('no cases match --id-prefix')
        result = dict(valid=True, total=len(cases)) if args.validate_only else score(cases, details=args.details)
    except (ValueError, OSError, OverflowError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
