"""Score action pairs or replay workspaces without real data, network or model."""
import argparse
from datetime import datetime, timezone
import hashlib
from itertools import product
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


def due_forms(value):
    """Construct equivalent encodings independently of the production parser."""
    if value is None:
        return [None]
    if isinstance(value, dict):
        day = value['date']
        if value['precision'] == 'date':
            return [day, value]
        stamp = datetime.fromisoformat(f"{day}T{value['time']}:00+08:00")
    elif 'T' not in value:
        return [value, dict(date=value, precision='date')]
    else:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    local = stamp.astimezone(same_event.BEIJING)
    utc = stamp.astimezone(timezone.utc)
    return [local.isoformat(), utc.isoformat().replace('+00:00', 'Z'),
            dict(date=local.date().isoformat(), time=local.strftime('%H:%M'), precision='datetime')]


def input_forms(event):
    courses = [event['course']] if event.get('course') else [None, '']
    return [dict(event, due=due, course=course) for due, course in product(due_forms(event.get('due')), courses)]


def check_forms(cases):
    """Only compare equivalent representations. Never invent a missing time or call a model."""
    count, failed = 0, []
    for row in cases:
        left, right = row['left'], row['right']
        baseline = same_event.compare(left, right)
        actions = same_event.features(left), same_event.features(right)
        mismatch = False
        for a, b in product(input_forms(left), input_forms(right)):
            count += 1
            prepared = same_event.features(a), same_event.features(b)
            mismatch |= (prepared != actions or same_event.compare_actions(*prepared, a, b) != baseline)
        if mismatch:
            failed.append(row['id'])
    return dict(variants=count, mismatched_ids=failed)


def score(cases, *, details=False, model=None):
    confusion = {key: dict(same=0, review=0, different=0) for key in ('same', 'different')}
    rows = []
    assisted = 0
    for case in cases:
        evidence = {} if details else None
        signals = {} if details else None
        rule = same_event.compare(case['left'], case['right'], diagnostics=evidence, signals=signals)
        decision, reason = rule
        if model is not None:
            suggestion = event_advice.advise(case['left'], case['right'], rule,
                                             lambda payload: model(case['id'], payload))
            if suggestion:
                decision, reason = suggestion['decision'], suggestion['reason']
                assisted += 1
        confusion[case['expected']][decision] += 1
        if details:
            rows.append(dict(id=case['id'], expected=case['expected'], decision=decision, reason=reason, signals=signals))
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
        report['rule_sha256'] = hashlib.sha256(Path(same_event.__file__).read_bytes()).hexdigest()
    return report


def score_groups(cases):
    """For the generated suite report whole families only, never individual predictions."""
    groups = {}
    for case in cases:
        groups.setdefault(case['id'].split('.')[0], []).append(case)
    return dict(score(cases), groups={key: score(group) for key, group in groups.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', nargs='?')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--workspace', action='store_true', help='Replay workspaces from a file or built-in scenarios')
    mode.add_argument('--isolated', action='store_true', help='Score the separate synthetic suite by family')
    parser.add_argument('--mail', action='store_true', help='Use mail selection in workspace replay')
    parser.add_argument('--validate-only', action='store_true')
    parser.add_argument('--details', action='store_true')
    parser.add_argument('--check-forms', action='store_true', help='Check rule invariance across equivalent JSON forms')
    parser.add_argument('--id-prefix', help='Score a subset after validating the whole file')
    parser.add_argument('--model', metavar='stub|FILE', help='Offline constant stub or recorded decisions by case ID')
    args = parser.parse_args()
    if args.mail and not args.workspace:
        parser.error('--mail requires --workspace')
    if args.validate_only and args.check_forms:
        parser.error('--check-forms requires scoring')
    if args.workspace and (args.model or args.details or args.check_forms):
        parser.error('--workspace accepts aggregate rule evaluation only')
    if args.isolated and (args.path or args.model or args.details or args.check_forms or args.id_prefix):
        parser.error('--isolated accepts aggregate rule evaluation only')
    if args.workspace and not args.path and args.id_prefix:
        parser.error('built-in workspace results cannot be filtered')
    try:
        if args.isolated or (args.workspace and not args.path):
            if __package__:
                from . import event_suites
            else:
                import event_suites
            data = json.dumps(event_suites.workspaces() if args.workspace else event_suites.pairs())
        else:
            data = sys.stdin.read() if args.path == '-' else Path(args.path or DEFAULT).read_text(encoding='utf-8')
        if args.workspace:
            if not __package__:
                sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from server import eval_workspaces
            cases = eval_workspaces.parse(data, unique_object)
        else:
            cases = parse(data)
        model = load_model(args.model, cases) if args.model is not None else None
        if args.id_prefix:
            cases = [case for case in cases if case['id'].startswith(args.id_prefix)]
            if not cases:
                raise ValueError('no cases match --id-prefix')
        if args.validate_only:
            result = dict(valid=True, total=len(cases))
        elif args.workspace:
            result = eval_workspaces.score(cases, mail=args.mail)
        elif args.isolated:
            result = score_groups(cases)
        else:
            result = score(cases, details=args.details, model=model)
        if args.check_forms:
            result['forms'] = check_forms(cases)
    except (ValueError, OSError, OverflowError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    if args.check_forms and result['forms']['mismatched_ids']:
        sys.exit(1)


if __name__ == '__main__':
    main()
