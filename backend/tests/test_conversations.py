"""Conversation persistence, access isolation, old records and deletion."""
from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from api import config, main, rag_jobs
from api.errors import ApiError
from rag_postgres_support import isolated_workspace, configure_api, login
from test_maritime_migrations import postgres_dsn
from api.validation import utc_now


@pytest.fixture(autouse=True)
def isolate_unused_vector_worker(monkeypatch):
    # These tests exercise saved conversations, not the optional embedding worker.
    monkeypatch.setattr(rag_jobs, 'fingerprint', lambda: 'conversation-test-no-embeddings')


def test_conversation_history_restore_delete_and_permissions(postgres_dsn, monkeypatch):
    with isolated_workspace(postgres_dsn) as (db, request_db):
        configure_api(monkeypatch, request_db)
        client = TestClient(main.app, base_url='http://localhost:5173')
        headers = login(client)
        # Run the normal document answer path, with deterministic empty retrieval.
        monkeypatch.setattr(request_db, 'search', lambda *a, **kw: [])
        first = client.post('/api/ask', headers=headers, json={'question':'첫 질문', 'task':'documents'}).json()
        root = first['id']
        for i in range(3):
            response = client.post('/api/ask', headers=headers, json={'question':f'후속 질문 {i}', 'task':'documents', 'conversationId':root})
            assert response.status_code == 200, response.text
            assert response.json()['conversationId'] == root
        history = client.get('/api/conversations').json()['history']
        assert len(history) == 1 and history[0]['count'] == 4
        restored = client.get('/api/conversations/'+root).json()
        assert [t['question'] for t in restored['turns']] == ['첫 질문','후속 질문 0','후속 질문 1','후속 질문 2']
        assert restored['turns'][0]['answer'] == first  # no translation / regeneration
        # Same storage path supports historical singleton records lacking conversationId.
        other = client.post('/api/ask', headers=headers, json={'question':'별도 질문', 'task':'documents'}).json()['id']
        assert len(client.get('/api/conversations').json()['history']) == 2
        crew = TestClient(main.app, base_url='http://localhost:5173')
        crew_headers = login(crew, 'crew')
        assert crew.get('/api/conversations').json()['history'] == []
        assert crew.get('/api/conversations/'+root).status_code == 404
        assert crew.post('/api/conversations/delete', headers=crew_headers, json={'id':root}).status_code == 404
        assert crew.post('/api/ask', headers=crew_headers, json={'question':'타인 대화', 'conversationId':root}).status_code == 404
        assert client.post('/api/conversations/delete', json={'id':root}).status_code == 403
        deleted = client.post('/api/conversations/delete', headers=headers, json={'id':root})
        assert deleted.status_code == 200 and deleted.json()['count'] == 4
        assert client.get('/api/conversations/'+root).status_code == 404
        assert client.post('/api/ask', headers=headers, json={'question':'삭제 후', 'conversationId':root}).status_code == 404
        assert [h['id'] for h in client.get('/api/conversations').json()['history']] == [other]
        assert db.one('SELECT count(*) AS n FROM query_owner')['n'] == 1


def test_conversation_rechecks_each_turn_evidence_and_no_100_turn_limit(postgres_dsn, monkeypatch):
    with isolated_workspace(postgres_dsn) as (db, _):
        user = db.one("SELECT * FROM users WHERE username='admin'")
        root = str(uuid4())
        for i in range(105):
            ident = root if i == 0 else str(uuid4())
            answer = {'id':ident, 'conversationId':root, 'evidence':[{'document_id':'denied'}] if i==7 else []}
            if i == 104:
                answer['relatedEvidence'] = [{'document_id': 'denied'}]
            db.run('INSERT INTO queries VALUES(%s,%s,%s,%s)', (ident,str(i),Jsonb(answer),utc_now()))
            db.run('INSERT INTO query_owner VALUES(%s,%s)', (ident,user['id']))
        monkeypatch.setattr(db,'can_read_document',lambda u,d: d!='denied')
        turns = db.conversation(user,root)['turns']
        assert len(turns) == 105
        assert turns[7]['answer'] is None and turns[7]['unavailable']
        assert turns[8]['answer']['id'] == turns[8]['id']
        assert turns[104]['answer'] is None and turns[104]['unavailable']
        history = {entry['id']: entry for entry in db.history(user)}
        assert history[turns[104]['id']]['answer'] is None
        assert len(db.conversations(user)) == 1


def test_document_preview_roles_and_saved_answer_counts_are_admin_only(postgres_dsn, monkeypatch):
    monkeypatch.setattr(config, "llm_settings", lambda: None)
    with isolated_workspace(postgres_dsn) as (db, request_db):
        configure_api(monkeypatch, request_db)
        doc = db.one("SELECT id,logical_id FROM documents WHERE logical_id='sample-carbon' AND active")
        crew = db.one("SELECT id FROM users WHERE username='crew'")
        ref = {'document_id': doc['id']}
        draft_id = None
        for answer in ({'evidence': [ref], 'relatedEvidence': [ref], 'reportDraft': {'sources': [doc['id']]}},
                       {'reportDraft': {'sources': [doc['id']]}},
                       {'reportContext': {'sources': [doc['id']]}},
                       {'catalog': {'kind': 'documents', 'items': [{'id': doc['id']}]}},
                       {'relatedEvidence': [{'document_id': 'unrelated'}]}):
            query_id = str(uuid4())
            if set(answer) == {'reportDraft'}:
                draft_id = query_id
                answer['reportDraft'].update(kind='daily', values={}, contextNote='private fixture excerpt')
            answer['id'] = query_id
            db.run('INSERT INTO queries VALUES(%s,%s,%s,%s)', (query_id, 'fixture', Jsonb(answer), utc_now()))
            db.run('INSERT INTO query_owner VALUES(%s,%s)', (query_id, crew['id']))

        admin = TestClient(main.app, base_url='http://localhost:5173')
        operator = TestClient(main.app, base_url='http://localhost:5173')
        login(admin)
        crew_headers = login(operator, 'crew')
        endpoint = '/api/documents/' + doc['id'] + '/access-impact'
        assert admin.get(endpoint).json() == {'answerCounts': {'operator': 4}}
        assert operator.get(endpoint).status_code == 403

        def listing(client):
            return {item['id']: item for item in client.get('/api/documents').json()['documents']}

        assert listing(admin)[doc['id']]['accessRoles'] == ['admin', 'operator', 'viewer']
        assert 'accessRoles' not in listing(operator)[doc['id']]
        db.save_document({'mode': 'metadata', 'document': {'id': doc['logical_id']},
                          'expectedId': doc['id'], 'meta': {'scope': 'admin'},
                          'expectedMetaRevision': db.document_meta(doc['id'])['revision']})
        assert listing(admin)[doc['id']]['accessRoles'] == ['admin']
        assert doc['id'] not in listing(operator)
        owner = db.one("SELECT * FROM users WHERE id=%s", (crew['id'],))
        for field in ('reportDraft', 'reportContext'):
            assert not db.can_read_answer(owner, {field: {'sources': [doc['id']]}})
        historical = operator.get('/api/conversations/' + draft_id).json()['turns'][0]
        assert historical['unavailable'] and historical['answer'] is None
        response = operator.post('/api/ask', headers=crew_headers, json={
            'question': '이 결과로 일일 운항 보고서 만들어 줘', 'conversationId': draft_id,
            'context': {'previousQueryId': draft_id}})
        assert response.status_code == 200, response.text
        assert response.json()['status'] == 'needs_input'
        assert 'private fixture excerpt' not in response.text and 'reportDraft' not in response.json()
