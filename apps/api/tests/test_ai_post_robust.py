"""Offline contract and safety tests for generated article drafts."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import ai_assistant as ai
from app.api.v1.auth import require_admin
from app.db.mongo import get_db
from app.main import app
from tests.fakes import FakeDB


@pytest.fixture
def setup(monkeypatch):
    payload = {
        "title": "Ảnh canvas", "summary": "Hướng dẫn chọn ảnh.",
        "content": '<h2>Chọn ảnh</h2><p>Nội dung.</p>' + ''.join(
            f"<img alt='old' data-ai-img = '{i}' />" for i in range(1, 4)),
        "cover_image_prompt": "Canvas print cover",
        "section_image_prompts": [{"prompt": f"Canvas scene {i}", "alt": 'Ảnh " < & >'} for i in range(3)],
    }
    chat = AsyncMock()
    chat.with_options = Mock(return_value=chat)
    chat.chat.completions.create.side_effect = lambda **kw: SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))])
    images = AsyncMock(return_value='https://images.test/new.png')
    monkeypatch.setattr(ai.settings, 'ai_api_key', 'test-only-key')
    monkeypatch.setattr(ai, '_make_client', lambda: chat)
    monkeypatch.setattr(ai, '_generate_image_via_vertex', images)
    app.dependency_overrides[require_admin] = lambda: 'admin'
    yield TestClient(app), payload, chat, images
    app.dependency_overrides.pop(require_admin, None)


def post(client, **kwargs):
    return client.post('/api/v1/admin/ai/generate-post', json={'topic': 'Canvas', **kwargs})


def test_defaults_safe_replacement_and_checks(setup):
    client, _, _, images = setup
    response = post(client)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['image_count'] == 4
    assert data['post']['is_published'] is False
    assert 'data-ai-img' not in data['post']['content']
    assert '&quot; &lt; &amp; &gt;' in data['post']['content']
    assert data['validation_checks']
    assert images.await_count == 4


@pytest.mark.parametrize('count', [1, 2, 4])
def test_exact_requested_count_and_instructions(setup, count):
    client, payload, chat, images = setup
    payload['section_image_prompts'] = [{'prompt': f'New image {i}', 'alt': 'Ảnh'} for i in range(count)]
    payload['content'] = '<h2>Title</h2><p>Text</p>' + ''.join(f'<img data-ai-img="{i}">' for i in range(1, count + 1))
    instructions = 'Không bán hàng.\nGiữ nguyên {chi tiết} bằng tiếng Việt.'
    response = post(client, inline_image_count=count, instructions=instructions)
    assert response.status_code == 200, response.text
    messages = chat.chat.completions.create.call_args.kwargs['messages']
    prompt = messages[-1]['content']
    assert instructions in prompt
    assert f'CHÍNH XÁC {count}' in prompt
    assert 'inanh24h.com' in prompt
    assert 'InAnh24h.vn' not in str(messages)
    assert 'không tự bịa' in str(messages).lower()
    assert images.await_count == count + 1
    chat.with_options.assert_called_once_with(max_retries=0, timeout=35.0)


@pytest.mark.parametrize('change', [
    {'title': ''}, {'summary': '  '}, {'content': '<p>No heading</p>'},
    {'cover_image_prompt': None}, {'section_image_prompts': []},
    {'section_image_prompts': [{'prompt': '', 'alt': ''}] * 3},
    {'tags': 'not-list'}, {'title': 123},
    {'content': '<h2>H</h2><p>P</p><script>alert(1)</script>'},
    {'content': '<h2>H</h2><p onclick="x()">P</p>'},
    {'content': '<h2>H</h2><p><a href="javascript:alert(1)">P</a></p>'},
    {'content': '<h2>H</h2><p>P</p>' + '<img data-ai-img="1">' * 3},
    {'content': '<h2>H</h2><p>P</p><img src="http://internal/secret">'},
    {'content': '<h2>H</h2><p>P</p><img data-ai-img="1" data-ai-img="2">'},
])
def test_invalid_output_rejected_before_image_spend(setup, change):
    client, payload, _, images = setup
    payload.update(change)
    response = post(client)
    assert response.status_code == 502, response.text
    images.assert_not_awaited()


@pytest.mark.parametrize('raw', ['[]', 'null', '"text"', '{bad json'])
def test_invalid_json_shape(setup, raw):
    client, _, chat, images = setup
    chat.chat.completions.create.side_effect = None
    chat.chat.completions.create.return_value = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=raw))])
    response = post(client)
    assert response.status_code == 502
    images.assert_not_awaited()


@pytest.mark.parametrize('failure', [None, RuntimeError('secret-provider-key')])
def test_image_failure_is_not_success(setup, failure):
    client, _, _, images = setup
    if isinstance(failure, Exception):
        images.side_effect = failure
    else:
        images.return_value = failure
    response = post(client)
    assert response.status_code == 502
    assert 'secret-provider-key' not in response.text
    assert 'retry' in response.text.lower()


def test_provider_failure_nonsecret(setup):
    client, _, chat, images = setup
    chat.chat.completions.create.side_effect = RuntimeError('secret-provider-key')
    response = post(client)
    assert response.status_code == 502
    assert 'secret-provider-key' not in response.text
    images.assert_not_awaited()


@pytest.mark.parametrize('fields', [{'inline_image_count': 0}, {'inline_image_count': 5}, {'instructions': 'x' * 6001}])
def test_request_limits(setup, fields):
    client, _, chat, images = setup
    assert post(client, **fields).status_code == 422
    chat.chat.completions.create.assert_not_awaited()
    images.assert_not_awaited()


def test_auth_required(monkeypatch):
    # Auth resolves its DB dependency even without credentials; never construct
    # a live Motor client from CI/runtime connection settings in this test.
    monkeypatch.setattr(ai.settings, 'mongodb_uri', 'not-a-live-mongodb-uri')
    app.dependency_overrides[get_db] = lambda: FakeDB()
    try:
        response = post(TestClient(app))
        assert response.status_code == 401, response.text
        assert response.json()['detail'] == 'Missing bearer token.'
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_image_timeout_and_parallelism(setup, monkeypatch):
    client, _, _, images = setup
    monkeypatch.setattr(ai, 'POST_IMAGE_TIMEOUT_SECONDS', 0.03, raising=False)
    active = peak = 0

    async def slow(*args, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(1)
        finally:
            active -= 1
    images.side_effect = slow
    response = post(client)
    assert response.status_code == 502
    assert peak <= 2
    assert active == 0


@pytest.mark.parametrize('phase', ['text', 'total'])
def test_request_time_budgets(setup, monkeypatch, phase):
    client, _, chat, images = setup
    if phase == 'text':
        monkeypatch.setattr(ai, 'TEXT_TIMEOUT_SECONDS', 0.01)
    else:
        monkeypatch.setattr(ai, 'POST_TOTAL_TIMEOUT_SECONDS', 0.01)

    async def slow(**kwargs):
        await asyncio.sleep(1)
    chat.chat.completions.create.side_effect = slow
    response = post(client)
    assert response.status_code == 502
    assert 'retry' in response.text.lower()
    images.assert_not_awaited()


def test_shared_replacement_escapes_and_preserves_other_markup():
    content = "<p>Text &amp; more</p><IMG alt='old' DATA-AI-IMG = '1' />"
    result = asyncio.run(ai._replace_inline_images(
        content, ['https://images.test/a?x="&y=2'], ['" onerror="alert(1) <&'],
    ))
    assert '<p>Text &amp; more</p>' in result
    assert 'src="https://images.test/a?x=&quot;&amp;y=2"' in result
    assert 'alt="&quot; onerror=&quot;alert(1) &lt;&amp;"' in result
    assert 'data-ai-img' not in result


@pytest.mark.parametrize('response_data, expected_calls', [
    ({'data': [{'b64_json': 'aW1hZ2U='}]}, 1),
    ({'data': [{'url': 'http://169.254.169.254/secret'}]}, 0),
])
def test_image_transport_uses_bytes_not_remote_downloads(monkeypatch, response_data, expected_calls):
    from unittest.mock import Mock

    monkeypatch.setattr(ai.settings, 'ai_api_key', 'test-only-key')
    response = Mock()
    response.json.return_value = response_data
    transport = AsyncMock()
    transport.post.return_value = response
    context = AsyncMock()
    context.__aenter__.return_value = transport
    monkeypatch.setattr(ai.httpx, 'AsyncClient', Mock(return_value=context))
    store = AsyncMock(return_value='/uploads/content/new.webp')
    monkeypatch.setattr(ai, 'store_image_bytes', store)
    result = asyncio.run(ai._generate_image_via_vertex('new scene'))
    assert store.await_count == expected_calls
    transport.get.assert_not_awaited()
    if expected_calls:
        store.assert_awaited_once_with(b'image', 'image/png', 'content')
        assert result == '/uploads/content/new.webp'
    else:
        assert result is None
