"""Verify the calculation demo against an explicitly selected authenticated app.

Run from the repository root with HAEDAP_VERIFY_USERNAME and
HAEDAP_VERIFY_PASSWORD set in the environment:
    python scripts/verify_calculation_context.py --base-url https://APP \
        --output output/calculation-context.json

Creates two conversations and six query-history entries. It does not edit ships,
documents, reports or existing queries, and does not delete the verification history.
Only fixed test questions, numerical results and check codes are exported; cookies,
credentials, document text and server query IDs are never included in the report.
HTTP success and a configured model are not a semantic model-quality verdict.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

import httpx


VERSION = 'HAEDAP-CALCULATION-VERIFY-1'
CASES = (
    {'id': 'initial', 'question': '연료 100t, 배출계수 3.114, DWT 30000t, 거리 2000nm로 배출량과 참고 집약도를 계산해줘',
     'emission': 311.4, 'intensity': 5.19},
    {'id': 'fuel_change', 'question': '연료만 200t로 바꾸면?', 'parent': 'initial', 'source': 'initial',
     'emission': 622.8, 'intensity': 10.38,
     'inputs': {'fuel': 200, 'factor': 3.114, 'dwt': 30000, 'distance': 2000}, 'changed': ['fuel']},
    {'id': 'unrelated', 'question': '등록된 문서 목록을 보여줘', 'parent': 'fuel_change', 'kind': 'other_topic'},
    {'id': 'resume', 'question': '아까 그 계산에서 거리만 1000nm로 바꾸면?', 'parent': 'unrelated', 'source': 'fuel_change',
     'emission': 622.8, 'intensity': 20.76,
     'inputs': {'fuel': 200, 'factor': 3.114, 'dwt': 30000, 'distance': 1000}, 'changed': ['distance']},
    {'id': 'separate_conversation', 'question': '연료만 200t로 바꾸면?', 'kind': 'missing_context'},
    {'id': 'return_to_first', 'question': '배출계수만 3.2로 바꾸면?', 'parent': 'resume', 'source': 'resume',
     'emission': 640, 'intensity': 640 / 30,
     'inputs': {'fuel': 200, 'factor': 3.2, 'dwt': 30000, 'distance': 1000}, 'changed': ['factor']},
)


class VerificationError(ValueError):
    """A bounded diagnostic code, never a server body or credential-bearing error."""
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def validate_url(value):
    parts = urlsplit(value)
    if (parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment
            or parts.path not in ('', '/')
            or parts.scheme == 'http' and parts.hostname not in ('localhost', '127.0.0.1', '::1')):
        raise ValueError('Use an HTTPS origin without credentials, query or path (HTTP is loopback-only).')
    # Validate malformed ports now, before any credentials can be sent.
    try:
        parts.port
    except ValueError:
        raise ValueError('Invalid app origin.') from None
    return value.rstrip('/')


def _json(response, code):
    try:
        value = response.json()
    except ValueError:
        raise VerificationError(code) from None
    if not isinstance(value, dict):
        raise VerificationError(code)
    return value


def _number(actual, expected):
    return (type(actual) in (int, float) and math.isfinite(actual)
            and math.isclose(actual, expected, rel_tol=1e-8, abs_tol=1e-8))


def check(case, answer, source=None):
    """Check only public calculation contracts, never guess from free-form text."""
    errors = []
    runs = answer.get('toolRuns')
    runs = runs if isinstance(runs, list) else []
    calculations = [r for r in runs if isinstance(r, dict) and r.get('name') == 'calculate_emissions']
    observed = {'status': answer.get('status') if answer.get('status') in
                ('completed', 'needs_input', 'insufficient_evidence', 'partial', 'unsupported') else 'unknown'}
    if case.get('kind') == 'missing_context':
        if answer.get('status') != 'needs_input' or runs:
            errors.append('UNLINKED_CONVERSATION_REUSED_VALUES')
    elif case.get('kind') == 'other_topic':
        catalog = answer.get('catalog')
        if (answer.get('status') != 'completed' or runs or answer.get('task') != 'workspace_catalog'
                or not isinstance(catalog, dict) or catalog.get('kind') != 'documents'
                or not isinstance(catalog.get('items'), list)):
            errors.append('UNRELATED_TOPIC_NOT_COMPLETED')
    else:
        if answer.get('status') != 'completed' or len(calculations) != 1 or len(runs) != 1:
            errors.append('CALCULATION_NOT_COMPLETED')
        else:
            run = calculations[0]
            for field in ('emission', 'intensity'):
                value = run.get(field)
                if type(value) in (int, float) and math.isfinite(value):
                    observed[field] = value
                if not _number(value, case[field]):
                    errors.append(field.upper() + '_MISMATCH')
            if 'officialCiiRating' not in run or run['officialCiiRating'] is not None:
                errors.append('UNEXPECTED_OFFICIAL_RATING')
            if run.get('units') != {'emission': 'tCO2', 'intensity': 'gCO2/(DWT·nm)'}:
                errors.append('CALCULATION_UNITS_MISMATCH')
        if 'inputs' in case:
            context = answer.get('calculationContext')
            if not isinstance(context, dict):
                errors.append('CALCULATION_CONTEXT_MISSING')
            else:
                inputs = context.get('inputs')
                if (not isinstance(inputs, dict) or set(inputs) != set(case['inputs'])
                        or any(not _number(inputs.get(k), v) for k, v in case['inputs'].items())):
                    errors.append('SAVED_INPUTS_MISMATCH')
                else:
                    observed['inputs'] = {k: inputs[k] for k in case['inputs']}
                if context.get('tool') != 'calculate_emissions':
                    errors.append('CONTEXT_TOOL_MISMATCH')
                if not source or context.get('sourceQueryId') != source.get('id'):
                    errors.append('CONTEXT_SOURCE_MISMATCH')
                if context.get('changedFields') != case['changed']:
                    errors.append('CHANGED_FIELDS_MISMATCH')
                reused = context.get('reusedFields')
                if (not isinstance(reused, list) or len(reused) != len(case['inputs']) - len(case['changed'])
                        or set(reused) != set(case['inputs']) - set(case['changed'])):
                    errors.append('REUSED_FIELDS_MISMATCH')
    return errors, observed


def verify(base_url, username, password, *, client=None, timeout=45):
    origin = validate_url(base_url)
    if not username or not password:
        raise VerificationError('CREDENTIALS_REQUIRED')
    if not 1 <= timeout <= 120:
        raise ValueError('Timeout must be between 1 and 120 seconds.')
    owned = client is None
    session = client or httpx.Client(timeout=timeout, follow_redirects=False)
    logged_in = False
    headers = {}
    report = {'version': VERSION, 'started_at': datetime.now(timezone.utc).isoformat(),
              'target': origin, 'verification_kind': 'authenticated_http_service',
              'model_semantic_quality_assessed': False, 'cases': [],
              'limits': ['Creates verification query history; does not delete existing data.',
                         'Model configuration and HTTP 200 do not establish real model quality.',
                         'No browser validation is performed by this CLI.']}
    try:
        health = session.get(origin + '/api/health', timeout=timeout, follow_redirects=False)
        if health.status_code != 200:
            raise VerificationError('HEALTH_HTTP_ERROR')
        health_data = _json(health, 'HEALTH_RESPONSE_INVALID')
        token = health_data.get('csrfToken')
        if not isinstance(token, str) or not token:
            raise VerificationError('CSRF_TOKEN_MISSING')
        headers = {'X-Haedap-Token': token}
        response = session.post(origin + '/api/auth/login', headers=headers,
                                json={'username': username, 'password': password}, timeout=timeout, follow_redirects=False)
        if response.status_code != 200:
            raise VerificationError('LOGIN_HTTP_ERROR')
        logged_in = True
        user = _json(response, 'LOGIN_RESPONSE_INVALID').get('user')
        if not isinstance(user, dict) or not user.get('id'):
            raise VerificationError('LOGIN_RESPONSE_INVALID')
        if user.get('must_change_password') or user.get('mustChangePassword'):
            raise VerificationError('PASSWORD_CHANGE_REQUIRED')
        report['server'] = {'model_configured_by_health': health_data.get('llmConfigured') is True}
        answers = {}
        root = None
        outcomes = {}
        for case in CASES:
            row = {'id': case['id'], 'question': case['question'], 'outcome': 'blocked', 'errors': []}
            parent = case.get('parent')
            if parent and outcomes.get(parent) != 'passed':
                row['errors'] = ['DEPENDENCY_NOT_PASSED']
            else:
                payload = {'question': case['question'], 'task': 'auto', 'language': 'ko', 'context': {}}
                if parent:
                    payload['context']['previousQueryId'] = answers[parent]['id']
                    payload['conversationId'] = root
                try:
                    response = session.post(origin + '/api/ask', headers=headers, json=payload,
                                            timeout=timeout, follow_redirects=False)
                    row['http_status'] = response.status_code
                    row['outcome'] = 'failed'
                    if response.status_code != 200:
                        row['errors'] = ['ASK_HTTP_ERROR']
                    else:
                        answer = _json(response, 'ASK_RESPONSE_INVALID')
                        errors, observed = check(case, answer, answers.get(case.get('source')))
                        row['observed'] = observed
                        if not isinstance(answer.get('id'), str) or not answer['id']:
                            errors.append('QUERY_ID_MISSING')
                        if parent and answer.get('conversationId') != root:
                            errors.append('CONVERSATION_MISMATCH')
                        if not parent and (answer.get('conversationId') not in (None, answer.get('id'))
                                           or case['id'] != 'initial' and answer.get('id') == root):
                            errors.append('NEW_CONVERSATION_MISMATCH')
                        row['errors'] = errors
                        row['outcome'] = 'failed' if errors else 'passed'
                        if row['outcome'] == 'passed':
                            answers[case['id']] = answer
                            if case['id'] == 'initial':
                                root = answer.get('conversationId') or answer['id']
                except (httpx.HTTPError, VerificationError):
                    row['outcome'], row['errors'] = 'failed', ['ASK_REQUEST_FAILED']
            report['cases'].append(row)
            outcomes[case['id']] = row['outcome']
        report['summary'] = {outcome: sum(r['outcome'] == outcome for r in report['cases'])
                             for outcome in ('passed', 'failed', 'blocked')}
        report['summary']['total'] = len(CASES)
        return report
    except httpx.HTTPError:
        raise VerificationError('CONNECTION_FAILED') from None
    finally:
        if logged_in:
            try:
                session.post(origin + '/api/auth/logout', headers=headers, timeout=timeout, follow_redirects=False)
            except httpx.HTTPError:
                pass
        if owned:
            session.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--base-url', required=True, help='HTTPS app origin; loopback HTTP is allowed for local tests.')
    parser.add_argument('--output', type=Path, required=True, help='Sanitized JSON verification report.')
    parser.add_argument('--timeout', type=float, default=45, help='Per-request timeout in seconds (1-120).')
    args = parser.parse_args(argv)
    try:
        result = verify(args.base_url, os.getenv('HAEDAP_VERIFY_USERNAME', ''),
                        os.getenv('HAEDAP_VERIFY_PASSWORD', ''), timeout=args.timeout)
    except (VerificationError, ValueError) as exc:
        code = exc.code if isinstance(exc, VerificationError) else 'INVALID_CONFIGURATION'
        print(json.dumps({'error': code}), file=sys.stderr)
        return 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result['summary']))
    return 0 if result['summary']['passed'] == len(CASES) else 1


if __name__ == '__main__':
    raise SystemExit(main())
