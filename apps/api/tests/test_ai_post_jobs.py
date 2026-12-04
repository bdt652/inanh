"""Offline async article job contracts; no external providers or Mongo required."""
import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi import BackgroundTasks, HTTPException
from fastapi.testclient import TestClient

from app.api.v1 import ai_assistant as ai
from app.api.v1.auth import require_admin
from app.db.mongo import get_db
from app.main import app
from tests.fakes import FakeDB

BASE = '/api/v1/admin/ai/post-jobs'


@pytest.fixture
def setup(monkeypatch):
    db = FakeDB()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_admin] = lambda: 'admin'
    monkeypatch.setattr(ai.settings, 'ai_api_key', 'test-key')
    generate = AsyncMock(return_value=ai.GeneratePostResponse(post={'title': 'Draft', 'is_published': False}))
    monkeypatch.setattr(ai, '_generate_post_draft', generate)
    yield TestClient(app), db, generate
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(require_admin, None)


def test_create_and_poll_success(setup):
    client, db, generate = setup
    response = client.post(BASE, json={'topic': 'Canvas'})
    assert response.status_code == 202, response.text
    data = response.json()
    assert data['status'] == 'pending'
    result = client.get(f"{BASE}/{data['id']}")
    assert result.status_code == 200
    assert result.json()['status'] == 'succeeded'
    assert result.json()['result']['post']['is_published'] is False
    assert db['ai_post_jobs'].docs[0]['owner'] == 'admin'
    assert generate.call_args.kwargs == {'text_timeout': 90.0, 'image_timeout': 120.0}


def test_quick_ack_without_generation(setup, monkeypatch):
    client, _, generate = setup
    tasks = []
    monkeypatch.setattr(BackgroundTasks, 'add_task', lambda self, *args, **kw: tasks.append(args))
    response = client.post(BASE, json={'topic': 'Canvas'})
    assert response.status_code == 202
    generate.assert_not_awaited()
    assert len(tasks) == 1


@pytest.mark.parametrize('error', [RuntimeError('secret-key'), HTTPException(502, 'secret-key')])
def test_failure_no_secrets(setup, error):
    client, _, generate = setup
    generate.side_effect = error
    data = client.post(BASE, json={'topic': 'Canvas'}).json()
    result = client.get(f"{BASE}/{data['id']}")
    assert result.json()['status'] == 'failed'
    assert result.json()['error']
    assert 'secret-key' not in result.text
    assert result.json()['result'] is None


def test_owner_expiry_and_stuck(setup):
    client, db, _ = setup
    now = datetime.now(UTC)
    for name, owner, expiry in [('other', 'someone', now + timedelta(hours=1)), ('expired', 'admin', now - timedelta(seconds=1)), ('stuck', 'admin', now + timedelta(hours=1))]:
        db['ai_post_jobs'].docs.append({'_id': name, 'owner': owner, 'status': 'pending', 'created_at': now - timedelta(minutes=11), 'expires_at': expiry})
    for name in ['other', 'expired', 'missing']:
        assert client.get(f'{BASE}/{name}').status_code == 404
    assert client.get(f'{BASE}/stuck').json()['status'] == 'failed'
    assert db['ai_post_jobs'].docs[-1]['status'] == 'failed'


def test_active_limit_and_validation(setup):
    client, db, generate = setup
    assert client.post(BASE, json={'topic': 'Canvas', 'inline_image_count': 5}).status_code == 422
    for i in range(2):
        db['ai_post_jobs'].docs.append({'_id': str(i), 'owner': 'admin', 'status': 'pending'})
    assert client.post(BASE, json={'topic': 'Canvas'}).status_code == 429
    generate.assert_not_awaited()


def test_job_total_timeout(setup, monkeypatch):
    client, _, generate = setup

    async def slow(*args, **kwargs):
        await asyncio.sleep(1)

    generate.side_effect = slow
    monkeypatch.setattr(ai, 'POST_JOB_TOTAL_TIMEOUT_SECONDS', 0.01)
    data = client.post(BASE, json={'topic': 'Canvas'}).json()
    result = client.get(f"{BASE}/{data['id']}").json()
    assert result['status'] == 'failed'
    assert 'timed out' in result['error']


def test_worker_concurrency_bound(setup, monkeypatch):
    _, db, generate = setup
    active = peak = 0

    async def run():
        nonlocal active, peak
        monkeypatch.setattr(ai, '_post_job_semaphore', asyncio.Semaphore(2))

        async def slow(*args, **kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.01)
                return ai.GeneratePostResponse(post={'is_published': False})
            finally:
                active -= 1

        generate.side_effect = slow
        for i in range(5):
            await db['ai_post_jobs'].insert_one({'_id': str(i), 'status': 'pending'})
        await asyncio.gather(*(ai._run_post_job(str(i), ai.GeneratePostRequest(topic='Canvas'), db) for i in range(5)))

    asyncio.run(run())
    assert peak == 2
    assert all(doc['status'] == 'succeeded' for doc in db['ai_post_jobs'].docs)


def test_auth_required(setup):
    client, _, generate = setup
    app.dependency_overrides.pop(require_admin)
    assert client.post(BASE, json={'topic': 'Canvas'}).status_code == 401
    assert client.get(f'{BASE}/missing').status_code == 401
    generate.assert_not_awaited()
