"""Synthetic management requests, public state and one-time credential boundaries."""
import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT/'schemas/phone-calendar-v0.1.schema.json').read_text(encoding='utf-8'))
EXAMPLES = json.loads((ROOT/'examples/phone-calendar-v01.json').read_text(encoding='utf-8'))


def validator(kind):
    return Draft202012Validator(dict(SCHEMA, **{'$ref':'#/$defs/'+kind}), format_checker=FormatChecker())


class PhoneCalendarContractTests(unittest.TestCase):
    def test_management_examples_and_legacy_creation_defaults(self):
        Draft202012Validator.check_schema(SCHEMA)
        for kind, example in EXAMPLES.items():
            if kind not in ('tasks','studyPlans'):
                with self.subTest(kind=kind):
                    validator(kind).validate(example)
        for kind in ('dav','feed'):
            validator('issue').validate(dict(kind=kind))
        validator('pairRequest').validate({})

    def test_status_does_not_echo_secrets_or_allow_device_only_fields_on_a_feed(self):
        state = EXAMPLES['state']
        public = state['connections'][0]
        for update in (dict(password='not-a-secret'),dict(url='https://example.test'),dict(kind='feed')):
            self.assertFalse(validator('state').is_valid(dict(state,connections=[dict(public,**update)])))
        self.assertFalse(validator('issue').is_valid(dict(kind='feed',syncDeletions=True)))

    def test_scope_and_restore_require_exact_versions(self):
        for kind, field in (('scopeUpdate','expectedScopeVersion'),('deletionPolicy','expectedPolicyVersion'),
                            ('restoreActivity','generation'),('restoreActivity','version'),('restoreActivity','expectedHidden')):
            example = EXAMPLES[kind].copy()
            del example[field]
            for value in (example, {**example,field:False}, {**example,field:-1}):
                self.assertFalse(validator(kind).is_valid(value))
        for kind in ('issue','scopeUpdate','pairRequest'):
            for flag in ('includeStudyPlans','includeActivities'):
                self.assertFalse(validator(kind).is_valid({**EXAMPLES[kind],flag:'true'}))
