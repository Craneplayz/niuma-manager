"""Validate and score structured action pairs without a database, network or model."""
import argparse
import json
from pathlib import Path
import sys

from jsonschema import Draft202012Validator, FormatChecker
if __package__:
    from . import event_advice, same_event
else:
    import event_advice, same_event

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


def load_model(value, cases):
    """No runtime model configuration is consulted, even with --model."""
    if value == 'stub':
        return lambda case_id, payload: dict(decision='same', reason='恒定 same 桩，测试规则保护')
    records = json.loads(Path(value).read_text(encoding='utf-8'), object_pairs_hook=unique_object)
    if not isinstance(records, dict) or records.keys() - {case['id'] for case in cases}:
        raise ValueError('model results must map known case IDs to predictions')
    for key, record in records.items():
        if not event_advice.valid(record):
            raise ValueError(f'invalid model result for {key}')
    return lambda case_id, payload: records.get(case_id)


def score(cases, *, details=False, model=None):
    confusion = {key: dict(same=0, review=0, different=0) for key in ('same', 'different')}
    rows = []
    assisted = 0
    for case in cases:
        evidence = {} if details else None
        rule = same_event.compare(case['left'], case['right'], diagnostics=evidence)
        decision, reason = rule
        if model is not None:
            suggestion = event_advice.advise(case['left'], case['right'], rule,
                                             lambda payload: model(case['id'], payload))
            if suggestion:
                decision, reason = suggestion['decision'], suggestion['reason']
                assisted += 1
        confusion[case['expected']][decision] += 1
        if details:
            rows.append(dict(id=case['id'], expected=case['expected'], decision=decision, reason=reason))
            if evidence:
                rows[-1]['overlap'] = evidence
            if model is not None:
                rows[-1].update(rule_decision=rule[0], rule_reason=rule[1], assisted=bool(suggestion))
    positive, negative = confusion['same'], confusion['different']
    p, n = sum(positive.values()), sum(negative.values())
    report = dict(total=p+n, positives=p, negatives=n, confusion=confusion)
    if model is not None:
        report['assisted'] = assisted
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
    parser.add_argument('--model', metavar='stub|FILE', help='Offline constant stub or recorded decisions by case ID')
    args = parser.parse_args()
    try:
        cases = parse(sys.stdin.read() if args.path == '-' else Path(args.path).read_text(encoding='utf-8'))
        model = load_model(args.model, cases) if args.model is not None else None
        if args.id_prefix:
            cases = [case for case in cases if case['id'].startswith(args.id_prefix)]
            if not cases:
                raise ValueError('no cases match --id-prefix')
        result = dict(valid=True, total=len(cases)) if args.validate_only else score(cases, details=args.details, model=model)
    except (ValueError, OSError, OverflowError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
