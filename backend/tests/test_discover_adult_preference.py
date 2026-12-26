"""Public-beta policy at the actual ASGI and provider HTTP boundaries; no real providers."""
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
import pytest

from app import aid_bridge, discover, fake_discover, providers
from app.settings import get_setting, set_setting


@pytest.fixture()
def catalog(client, monkeypatch, tmp_path):
    calls = []
    risu_adult = {**fake_discover.RISU[0], 'id': '33333333-2222-3333-4444-555555555555',
                  'name': 'Rated sample', 'img': 'rated-sample', 'tags': ['fantasy'], 'nsfw': True}

    def handle(request):
        calls.append(request.url)
        # Simulate upstream ignoring its own flag: NEXUS must still filter.
        if request.url.host == 'sv.risuai.xyz' and request.url.path.startswith('/realm/'):
            return httpx.Response(200, json=[fake_discover.RISU[0], risu_adult])
        if request.url.host == 'sv.risuai.xyz' and request.url.path.endswith(risu_adult['id']):
            return httpx.Response(200, json=risu_adult)
        return fake_discover._handler(request)

    monkeypatch.setattr(providers, 'transport', httpx.MockTransport(handle))
    monkeypatch.setattr(aid_bridge, '_fake_runner', fake_discover.aid_runner)
    monkeypatch.setattr(discover, 'THUMB_DIR', tmp_path / 'cache')
    providers.clear_cache()
    yield client, calls, risu_adult['id']
    providers.clear_cache()
    client.put('/api/settings', json={'discover_online': False, 'discover_adult_listings': False}).raise_for_status()


def test_missing_preference_is_off_even_with_legacy_policy_and_query_override(catalog):
    client, calls, _ = catalog
    client.portal.call(set_setting, 'discover_adult_listings', None)
    client.portal.call(set_setting, 'adult_mode', True)
    assert client.get('/api/discover/meta').json().get('discover_adult_listings') is False
    client.put('/api/settings', json={'discover_online': True}).raise_for_status()
    result = client.get('/api/discover/search', params={'adult': True}).raise_for_status().json()
    assert result['adult'] is False
    assert {i['provider'] for i in result['items']} == {'chub', 'risu'}
    assert all(i['rating'] != 'nsfw' for i in result['items'])
    assert any(u.params.get('nsfw') == 'false' for u in calls if u.host == 'api.chub.ai')
    assert any('nsfw==false' in u.path for u in calls if u.host == 'sv.risuai.xyz')


def test_preference_round_trip_filters_saved_covers_and_leaves_private_story_intact(catalog):
    client, calls, risu_adult = catalog
    client.put('/api/settings', json={'discover_online': True, 'discover_max_mb': 60}).raise_for_status()
    client.portal.call(set_setting, 'blur_explicit', True)  # raw legacy value must stay untouched
    saved = client.put('/api/settings', json={'discover_adult_listings': True}).raise_for_status().json()
    assert saved.get('discover_adult_listings') is True and saved['discover_max_mb'] == 60
    assert client.portal.call(get_setting, 'blur_explicit') is True
    assert client.get('/api/discover/meta').json()['discover_adult_listings'] is True
    for provider, key, query in [('chub', 'tester/velvet-night', 'velvet'), ('risu', risu_adult, '')]:
        result = client.get('/api/discover/search', params={'provider': provider, 'q': query}).raise_for_status().json()
        item = next(i for i in result['items'] if i['key'] == key)
        assert item['rating'] == 'nsfw'
        path = item['thumb_url']
        cover = client.get(path).raise_for_status()
        assert cover.headers['Cache-Control'] == 'no-store' and cover.content == fake_discover.PLACEHOLDER
        client.post('/api/discover/favorite', json={'item': item}).raise_for_status()
    assert any(u.params.get('nsfw') == 'true' for u in calls if u.host == 'api.chub.ai')
    assert any('nsfw==true' in u.path for u in calls if u.host == 'sv.risuai.xyz')
    adv = client.post('/api/adventures', json={'title': 'Paper lantern', 'opening': 'A lantern lights the quay.'}).raise_for_status().json()
    client.patch(f"/api/adventures/{adv['id']}", json={'content_rating': 'explicit'}).raise_for_status()
    client.put('/api/settings', json={'discover_adult_listings': False}).raise_for_status()
    assert client.get(path).status_code == 403  # already cached; old URL is no bypass
    assert client.get('/api/discover/thumb', params={'u': item['thumb']}).status_code == 403
    assert client.get('/api/discover/item', params={'provider': 'risu', 'kind': 'character', 'key': risu_adult}).status_code == 403
    assert not any(i['rating'] == 'nsfw' for i in client.get('/api/discover/saved').json()['items'])
    story = client.get(f"/api/adventures/{adv['id']}/story").raise_for_status().json()
    assert story['path'][0]['content'] == 'A lantern lights the quay.'
    assert client.get(f"/api/adventures/{adv['id']}").json()['content_rating'] == 'explicit'
    client.put('/api/settings', json={'discover_adult_listings': True}).raise_for_status()
    assert {i['provider'] for i in client.get('/api/discover/saved').json()['items'] if i['rating'] == 'nsfw'} == {'chub', 'risu'}


def test_companion_listing_filter_does_not_require_chub_risu_online(catalog):
    client, calls, _ = catalog
    client.put('/api/settings', json={'discover_online': False, 'discover_adult_listings': False}).raise_for_status()
    bridge = '/api/aidungeon/bridge'
    assert 'Mature' not in client.get(f'{bridge}/status').json()['ratings']
    assert all(i['rating'] != 'nsfw' for i in client.get(f'{bridge}/search', params={'rating': 'Mature'}).json()['items'])
    assert client.get(f'{bridge}/scenario/adult001').status_code == 403
    client.put('/api/settings', json={'discover_adult_listings': True}).raise_for_status()
    rated = client.get(f'{bridge}/search', params={'rating': 'Mature'}).raise_for_status().json()['items']
    assert [i['key'] for i in rated] == ['adult001'] and not calls


def test_relabelled_cover_cannot_be_reissued_via_a_saved_item(catalog):
    client, calls, _ = catalog
    client.put('/api/settings', json={'discover_online': True, 'discover_adult_listings': True}).raise_for_status()
    item = client.get('/api/discover/search', params={'provider': 'chub', 'q': 'velvet'}).json()['items'][0]
    client.post('/api/discover/favorite', json={'item': item}).raise_for_status()
    client.put('/api/settings', json={'discover_adult_listings': False}).raise_for_status()
    calls.clear()
    path = urlsplit(item['thumb_url'])
    tampered = {**dict(parse_qsl(path.query)), 'adult': '0'}
    assert client.get(f'{path.path}?{urlencode(tampered)}').status_code == 403
    fake = {**item, 'rating': 'sfw'}
    assert client.post('/api/discover/favorite', json={'item': fake}).status_code == 400
    assert not any(i['key'] == item['key'] for i in client.get('/api/discover/saved').json()['items'])
    assert not calls


def test_discover_offline_calls_no_provider_even_when_adult_preference_enabled(catalog):
    client, calls, _ = catalog
    client.put('/api/settings', json={'discover_online': True, 'discover_adult_listings': True}).raise_for_status()
    item = client.get('/api/discover/search', params={'provider': 'chub', 'q': 'velvet'}).json()['items'][0]
    cold = client.get('/api/discover/search', params={'provider': 'risu'}).json()['items'][0]['thumb_url']
    client.get(item['thumb_url']).raise_for_status()
    client.put('/api/settings', json={'discover_online': False}).raise_for_status()
    calls.clear()
    assert client.get('/api/discover/meta').raise_for_status().json()['online'] is False
    assert client.get('/api/discover/saved').status_code == 200
    assert client.get('/api/discover/search').status_code == 409
    assert client.get('/api/discover/item', params={'provider': 'chub', 'kind': 'character', 'key': item['key']}).status_code == 409
    assert client.post('/api/discover/import', json={'provider': 'chub', 'kind': 'character', 'key': item['key']}).status_code == 409
    assert client.get(item['thumb_url']).status_code == 200  # already cached locally
    assert client.get(cold).status_code == 409  # no call to fill a cold cache
    local = client.post('/api/discover/import-file', files={'file': ('rated.json', b'{"name":"Local sample","first_mes":"The ferry arrives.","tags":["nsfw"]}', 'application/json')})
    assert local.raise_for_status().json()['scenarios'][0]['opening'] == 'The ferry arrives.'
    assert not calls
