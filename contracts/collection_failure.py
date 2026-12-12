"""Safe optional crawler failure receipt; no arbitrary strings are admitted."""
import json

VERSION = 'collection-failure/0.1'
STAGES = ('credentials', 'browser', 'login', 'navigation', 'export', 'collection')
CODES = ('operation_failed', 'timeout', 'http_error', 'session_expired', 'site_unreachable', 'verification_required')
STAGE_ERRORS = dict(credentials='teaching_credentials', browser='crawler_dependency',
                    login='teaching_login_failed', navigation='teaching_page_failed',
                    export='teaching_export_failed', collection='collection_failed')
CAUSE_ERRORS = dict(session_expired='teaching_login_failed', timeout='teaching_timeout',
                    verification_required='teaching_verification_required', site_unreachable='teaching_unreachable',
                    http_error='teaching_page_failed')


def user_code(cause):
    return CAUSE_ERRORS.get(cause['code'], STAGE_ERRORS[cause['stage']])



SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'required': ['contract_version', 'stage', 'code'],
    'properties': {'contract_version': {'const': VERSION}, 'stage': {'enum': list(STAGES)},
                   'code': {'enum': list(CODES)}},
}


def parse_failure(stderr):
    """Old/foreign/oversized diagnostics remain unknown; never echo stderr."""
    if not isinstance(stderr, str) or len(stderr) > 16384:
        return None
    for line in reversed(stderr.splitlines()[-16:]):
        try:
            value = json.loads(line)
        except (ValueError, TypeError, RecursionError):
            continue
        if (isinstance(value, dict) and set(value) == set(SCHEMA['required'])
                and value.get('contract_version') == VERSION
                and value.get('stage') in STAGES and value.get('code') in CODES):
            return value
    return None
