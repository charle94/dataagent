from __future__ import annotations

from fastapi.testclient import TestClient

from pi_data_agent.web.app import app


client = TestClient(app)


def test_health():
    r = client.get('/api/health')
    assert r.status_code == 200
    assert r.json()['ok'] is True


def test_session_create_and_sample_tables():
    r = client.post('/api/session')
    assert r.status_code == 200
    data = r.json()
    assert 'session_id' in data
    assert 'api_key' not in str(data).lower() or data['model'].get('api_key') in (None,)
    assert 'sk-' not in str(data)
    sid = data['session_id']
    r2 = client.get(f'/api/session/{sid}/tables')
    assert r2.status_code == 200
    names = {t['name'] for t in r2.json()['tables']}
    assert 'customers' in names
    assert 'loans' in names


def test_reject_bad_upload_suffix(tmp_path=None):
    r = client.post('/api/session')
    sid = r.json()['session_id']
    files = {'file': ('evil.exe', b'MZ', 'application/octet-stream')}
    r2 = client.post(f'/api/session/{sid}/upload', files=files)
    assert r2.status_code == 400


def test_search_without_ontology_empty():
    r = client.post('/api/session')
    sid = r.json()['session_id']
    r2 = client.post(f'/api/session/{sid}/search', json={'query': '贷款'})
    assert r2.status_code == 200
    assert isinstance(r2.json()['hits'], list)
