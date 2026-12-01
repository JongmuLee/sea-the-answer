"""Reproducible demo verifier transport contracts, using synthetic HTTP responses.

These validate the verifier, not deployed server or external model behavior.
"""
import importlib.util
import json
from pathlib import Path
import re
import sys
from copy import deepcopy

import httpx
import pytest


SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'verify_calculation_context.py'
NAME = 'haedap_verify_calculation_context_test'
BASE = 'https://demo.example.test'
USERNAME = 'demo-user-private'
PASSWORD = 'test-password-private-2026'
TOKEN = 'test-csrf-private'
COOKIE = 'test-session-private'
CASE_IDS = ['initial', 'fuel_change', 'unrelated', 'resume', 'separate_conversation', 'return_to_first']
IDS = {name: f'{i:08d}-1111-4111-8111-111111111111' for i, name in enumerate(CASE_IDS, 1)}
INPUTS = {
    'initial': {'fuel': 100, 'factor': 3.114, 'dwt': 30000, 'distance': 2000},
    'fuel_change': {'fuel': 200, 'factor': 3.114, 'dwt': 30000, 'distance': 2000},
    'resume': {'fuel': 200, 'factor': 3.114, 'dwt': 30000, 'distance': 1000},
    'return_to_first': {'fuel': 200, 'factor': 3.2, 'dwt': 30000, 'distance': 1000},
}
SOURCES = {'fuel_change': 'initial', 'resume': 'fuel_change', 'return_to_first': 'resume'}
CHANGED = {'fuel_change': 'fuel', 'resume': 'distance', 'return_to_first': 'factor'}


@pytest.fixture(scope='module')
def verifier():
    spec = importlib.util.spec_from_file_location(NAME, SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[NAME] = module
    spec.loader.exec_module(module)
    return module


def answer(case, question):
    body = {'id': IDS[case], 'conversationId': IDS['initial'], 'question': question,
            'status': 'completed', 'task': 'tool', 'generation': 'tool', 'toolRuns': [],
            'notice': 'raw answer body must not be copied', 'evidence': [], 'warnings': []}
    if case == 'separate_conversation':
        body.update(conversationId=IDS[case], task='clarification', status='needs_input',
                    warnings=['CALCULATION_CONTEXT_REQUIRED'])
    elif case == 'unrelated':
        body.update(task='workspace_catalog', catalog={'kind': 'documents', 'items': []})
    else:
        values = INPUTS[case]
        co2 = values['fuel'] * values['factor']
        body['toolRuns'] = [{'id': 'run-private-' + case, 'name': 'calculate_emissions',
                            'version': 'HAEDAP-EMISSIONS-1', 'emission': co2,
                            'intensity': co2 * 1e6 / (values['dwt'] * values['distance']),
                            'officialCiiRating': None,
                            'units': {'emission': 'tCO2', 'intensity': 'gCO2/(DWT·nm)'}}]
        if case in SOURCES:
            changed = CHANGED[case]
            body['calculationContext'] = {'sourceQueryId': IDS[SOURCES[case]],
                'tool': 'calculate_emissions', 'inputs': deepcopy(values), 'changedFields': [changed],
                'reusedFields': [key for key in values if key != changed]}
    return body


class DemoServer:
    def __init__(self, mutate=None, *, login_status=200, redirect=False):
        self.requests = []
        self.asks = {}
        self.mutate = mutate
        self.login_status = login_status
        self.redirect = redirect

    def __call__(self, request):
        self.requests.append(request)
        path = request.url.path
        if request.method == 'GET' and path == '/api/health':
            return httpx.Response(200, json={'ok': True, 'csrfToken': TOKEN,
                'llmConfigured': True, 'authenticated': False, 'version': 'test'})
        if path == '/api/auth/login':
            assert json.loads(request.content) == {'username': USERNAME, 'password': PASSWORD}
            assert request.headers['X-Haedap-Token'] == TOKEN
            if self.redirect:
                return httpx.Response(307, headers={'Location': 'https://untrusted.invalid/capture'})
            if self.login_status != 200:
                return httpx.Response(self.login_status, json={'error': {'message': PASSWORD}})
            return httpx.Response(200, headers={'set-cookie': f'haedap_session={COOKIE}; Path=/; Secure'},
                json={'user': {'id': 'private-user-id', 'role': 'operator',
                               'username': USERNAME, 'must_change_password': False}})
        if path == '/api/auth/logout':
            assert request.headers['X-Haedap-Token'] == TOKEN
            return httpx.Response(200, json={'ok': True})
        assert path == '/api/ask', str(request.url)
        assert request.method == 'POST'
        assert request.headers['X-Haedap-Token'] == TOKEN
        assert COOKIE in request.headers.get('cookie', '')
        payload = json.loads(request.content)
        question = payload['question']
        if '3.2' in question:
            case = 'return_to_first'
        elif '1000' in question and '거리' in question:
            case = 'resume'
        elif '문서' in question:
            case = 'unrelated'
        elif '3.114' in question:
            case = 'initial'
        elif payload.get('conversationId'):
            case = 'fuel_change'
        else:
            case = 'separate_conversation'
        assert case not in self.asks, f'Duplicate demo case: {case}'
        self.asks[case] = payload
        body = answer(case, question)
        if self.mutate:
            self.mutate(case, body)
        return httpx.Response(200, json=body)


def run(verifier, server):
    with httpx.Client(transport=httpx.MockTransport(server), follow_redirects=True) as client:
        return verifier.verify(BASE, USERNAME, PASSWORD, client=client)


def cases(report):
    return {row['id']: row for row in report['cases']}


def test_full_demo_checks_math_provenance_and_exact_conversation_links(verifier):
    server = DemoServer()
    report = run(verifier, server)
    assert [row['id'] for row in report['cases']] == CASE_IDS
    assert report['summary'] == {'passed': 6, 'failed': 0, 'blocked': 0, 'total': 6}
    assert all(row['outcome'] == 'passed' and row['errors'] == [] for row in report['cases'])
    assert list(server.asks) == CASE_IDS
    for root in ['initial', 'separate_conversation']:
        assert not server.asks[root].get('conversationId')
        assert not server.asks[root].get('context', {}).get('previousQueryId')
    parents = {'fuel_change': 'initial', 'unrelated': 'fuel_change',
               'resume': 'unrelated', 'return_to_first': 'resume'}
    for case, parent in parents.items():
        assert server.asks[case]['conversationId'] == IDS['initial']
        assert server.asks[case]['context']['previousQueryId'] == IDS[parent]
    assert server.requests[-1].url.path == '/api/auth/logout'


@pytest.mark.parametrize('defect', ['emission', 'intensity', 'metadata', 'source', 'inputs', 'changed', 'reused', 'units'])
def test_http_200_is_failed_for_wrong_arithmetic_or_missing_provenance(verifier, defect):
    def mutate(case, body):
        if case != 'fuel_change':
            return
        if defect in ('emission', 'intensity'):
            body['toolRuns'][0][defect] = 999
        elif defect == 'metadata':
            body.pop('calculationContext')
        elif defect == 'source':
            body['calculationContext']['sourceQueryId'] = IDS['separate_conversation']
        elif defect == 'inputs':
            body['calculationContext']['inputs']['distance'] = 999
        elif defect == 'changed':
            body['calculationContext']['changedFields'] = ['fuel', 'distance']
        elif defect == 'units':
            body['toolRuns'][0]['units']['emission'] = 'kgCO2'
        else:
            body['calculationContext']['reusedFields'] = ['factor']
    report = run(verifier, DemoServer(mutate))
    row = cases(report)['fuel_change']
    assert row['outcome'] == 'failed' and row['errors']
    assert report['summary']['failed'] >= 1
    assert cases(report)['separate_conversation']['outcome'] == 'passed'


def test_new_conversation_must_not_inherit_even_if_http_200_returns_correct_numbers(verifier):
    def mutate(case, body):
        if case == 'separate_conversation':
            body.update(answer('fuel_change', body['question']))
    report = run(verifier, DemoServer(mutate))
    assert cases(report)['separate_conversation']['outcome'] == 'failed'
    assert cases(report)['return_to_first']['outcome'] == 'passed'


@pytest.mark.parametrize('defect', ['empty_completed', 'noncatalog'])
def test_unrelated_question_requires_actual_document_catalog_response(verifier, defect):
    def mutate(case, body):
        if case == 'unrelated':
            if defect == 'empty_completed':
                body.clear()
                body.update(id=IDS[case], conversationId=IDS['initial'], status='completed')
            else:
                body.update(task='documents', catalog={'kind': 'documents', 'items': []})
    report = run(verifier, DemoServer(mutate))
    row = cases(report)['unrelated']
    assert row['outcome'] == 'failed'
    assert 'UNRELATED_TOPIC_NOT_COMPLETED' in row['errors']
    assert cases(report)['separate_conversation']['outcome'] == 'passed'


def test_unlinked_case_cannot_silently_return_the_first_conversation_id(verifier):
    def mutate(case, body):
        if case == 'separate_conversation':
            body['conversationId'] = IDS['initial']
    report = run(verifier, DemoServer(mutate))
    row = cases(report)['separate_conversation']
    assert row['outcome'] == 'failed' and row['errors']
    assert cases(report)['return_to_first']['outcome'] == 'passed'


def test_initial_failure_blocks_only_dependent_cases_and_still_logs_out(verifier):
    def mutate(case, body):
        if case == 'initial':
            body['toolRuns'][0]['emission'] = 999
    server = DemoServer(mutate)
    report = run(verifier, server)
    rows = cases(report)
    assert rows['initial']['outcome'] == 'failed'
    assert rows['separate_conversation']['outcome'] == 'passed'
    assert all(rows[name]['outcome'] == 'blocked' for name in ('fuel_change', 'unrelated', 'resume', 'return_to_first'))
    assert set(server.asks) == {'initial', 'separate_conversation'}
    assert server.requests[-1].url.path == '/api/auth/logout'


def test_report_never_copies_authentication_material_raw_answers_or_private_identifiers(verifier):
    report = run(verifier, DemoServer())
    encoded = json.dumps(report, ensure_ascii=False)
    for private in [USERNAME, PASSWORD, TOKEN, COOKIE, 'raw answer body must not be copied',
                    'private-user-id', 'run-private-', *IDS.values()]:
        assert private not in encoded
    for row in report['cases']:
        assert isinstance(row['question'], str)
        assert isinstance(row['errors'], list)
        assert all(re.fullmatch(r'[A-Z][A-Z0-9_]*', value) for value in row['errors'])


@pytest.mark.parametrize('status', [401, 403, 500])
def test_failed_login_never_sends_demo_questions_and_uses_safe_error_codes(verifier, status):
    server = DemoServer(login_status=status)
    with pytest.raises(verifier.VerificationError) as caught:
        run(verifier, server)
    assert not server.asks
    assert re.fullmatch(r'[A-Z][A-Z0-9_]*', caught.value.code)
    assert PASSWORD not in str(caught.value) and USERNAME not in str(caught.value)


def test_auth_redirect_does_not_forward_credentials_even_with_redirect_following_client(verifier):
    server = DemoServer(redirect=True)
    with pytest.raises(verifier.VerificationError):
        run(verifier, server)
    assert not server.asks
    assert all(request.url.host == 'demo.example.test' for request in server.requests)


@pytest.mark.parametrize('url', [
    'http://demo.example.test', 'https://user:password@demo.example.test',
    'https://demo.example.test?token=secret', 'https://demo.example.test/#secret',
    'file:///tmp/not-http', 'https://',
])
def test_invalid_or_credential_bearing_url_is_rejected_before_any_request(verifier, url):
    server = DemoServer()
    with httpx.Client(transport=httpx.MockTransport(server)) as client:
        with pytest.raises(ValueError):
            verifier.verify(url, USERNAME, PASSWORD, client=client)
    assert server.requests == []


def test_network_error_does_not_expose_raw_exception_or_credentials(verifier):
    def unavailable(request):
        raise httpx.ConnectError('private transport details ' + PASSWORD, request=request)
    with httpx.Client(transport=httpx.MockTransport(unavailable)) as client:
        with pytest.raises(verifier.VerificationError) as caught:
            verifier.verify(BASE, USERNAME, PASSWORD, client=client)
    assert re.fullmatch(r'[A-Z][A-Z0-9_]*', caught.value.code)
    assert PASSWORD not in str(caught.value) and 'private transport details' not in str(caught.value)


def test_cli_uses_required_environment_credentials_and_writes_only_safe_report(verifier, monkeypatch, tmp_path):
    monkeypatch.setenv('HAEDAP_VERIFY_USERNAME', USERNAME)
    monkeypatch.setenv('HAEDAP_VERIFY_PASSWORD', PASSWORD)
    called = []
    expected = {'cases': [], 'summary': {'passed': 6, 'failed': 0, 'blocked': 0, 'total': 6}}
    def verify(base, username, password, **kwargs):
        called.append((base, username, password))
        return expected
    monkeypatch.setattr(verifier, 'verify', verify)
    target = tmp_path / 'demo-report.json'
    assert verifier.main(['--base-url', BASE, '--output', str(target)]) == 0
    assert called == [(BASE, USERNAME, PASSWORD)]
    assert json.loads(target.read_text(encoding='utf-8')) == expected


def test_cli_without_credentials_stops_before_any_network_work(verifier, monkeypatch, capsys, tmp_path):
    monkeypatch.delenv('HAEDAP_VERIFY_USERNAME', raising=False)
    monkeypatch.delenv('HAEDAP_VERIFY_PASSWORD', raising=False)
    monkeypatch.setattr(verifier.httpx, 'Client', lambda *a, **k: pytest.fail('Missing credentials must not open an HTTP client'))
    assert verifier.main(['--base-url', BASE, '--output', str(tmp_path / 'missing.json')]) != 0
    output = capsys.readouterr()
    assert PASSWORD not in output.out + output.err
