import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest

import main as m

run = asyncio.run
NOW = datetime(2026, 1, 10, tzinfo=UTC)
PY = {'info': {'version': '1', 'license_expression': 'MIT', 'requires_python': '>=3',
               'requires_dist': ['x', 'y'], 'project_urls': {'Source Code': 'https://example.org/r'}},
      'releases': {'0': [], '1': [{'upload_time': '2026-01-09'}, {'upload_time': '2026-01-07'}],
                   '2rc': [{'upload_time_iso_8601': '2026-01-08T00:00:00Z'}]}}
JS = {'dist-tags': {'latest': '2'}, 'versions': {'1': {}, '2': {'engines': {'node': '>=18'},
      'dependencies': {'x': '*'}, 'license': {'type': 'ISC'}}}, 'maintainers': [{}, {}],
      'repository': {'url': 'git+https://example.org/r.git'},
      'time': {'modified': '2026-01-09', '2': '2026-01-05', '1': '2026-01-01'}}


@pytest.mark.parametrize('value', [None, [], 'z', {}, [None], [1], [''], ['.'], ['pypi:x/1'],
                                   ['npm:../x'], ['npm:@x'], ['npm:@x/y/z'], ['bad:x'], ['a:b:c'],
                                   ['npm:x?y'], ['npm:x%2fy'], ['pypi:x-'], ['npm:' + 'z'*215]])
def test_invalid_packages(value):
    with pytest.raises(ValueError):
        m.validate({'packages': value})


@pytest.mark.parametrize('key,value', [('defaultEcosystem', 'other'), ('includeDownloads', 1),
    ('maxResults', 0), ('maxResults', 501), ('maxResults', True), ('includeRecentReleases', -1),
    ('includeRecentReleases', 21), ('includeRecentReleases', 1.2)])
def test_invalid_options(key, value):
    with pytest.raises(ValueError):
        m.validate({'packages': ['x'], key: value})


def test_normalization():
    assert m.validate({'packages': ['A_.b', 'pypi:a-b', 'npm:a-b']}) == [('pypi', 'a-b'), ('npm', 'a-b')]
    assert m.validate({'packages': [' @org/name '], 'defaultEcosystem': 'npm'}) == [('npm', '@org/name')]


@pytest.mark.parametrize('days,points', [(None, 0), (0, 40), (30, 40), (31, 30), (90, 30),
                                         (91, 15), (365, 15), (366, 0)])
def test_recency(days, points):
    assert m.health(days, None, None, None) == points


@pytest.mark.parametrize('week,points', [(None, 0), (0, 0), (1, 10), (999, 10), (1000, 20),
                                         (99999, 20), (100000, 30)])
def test_velocity(week, points):
    assert m.health(0, 'MIT', 'url', week) == 70 + points
    assert m.health(None, 'MIT', None, week) == 15 + points


def test_pypi():
    row = m.normalize('pypi', 'x', PY, 3, 5, 1, NOW)
    assert row['totalReleases'] == 3 and row['daysSinceLastRelease'] == 3
    assert row['recentReleases'] == [{'version': '2rc', 'releasedAt': '2026-01-08T00:00:00+00:00'}]
    assert row['license'] == 'MIT' and row['repositoryUrl'] == 'https://example.org/r'
    assert row['requiresPythonOrEngines'] == '>=3' and row['dependenciesCount'] == 2
    assert row['maintainersCount'] is None


def test_npm():
    row = m.normalize('npm', '@a/b', JS, 0, 0, 5, NOW)
    assert row['downloadStatsAvailable'] and row['daysSinceLastRelease'] == 5
    assert row['requiresPythonOrEngines'] == {'node': '>=18'} and row['license'] == 'ISC'
    assert row['dependenciesCount'] == 1 and row['maintainersCount'] == 2
    assert row['repositoryUrl'] == 'https://example.org/r'
    assert [r['version'] for r in row['recentReleases']] == ['2', '1']
    assert row['registryUrl'].endswith('/@a/b')


@pytest.mark.parametrize('eco,doc', [('npm', JS), ('pypi', PY)])
def test_schema(eco, doc):
    row = m.normalize(eco, 'x', doc, None, None, 0, NOW)
    assert row['recentReleases'] == [] and not row['downloadStatsAvailable']
    schema = json.loads(Path('.actor/dataset_schema.json').read_text())
    assert set(row) == set(schema['views']['overview']['transformation']['fields'])


def test_missing_dates():
    row = m.normalize('npm', 'x', dict(JS, time={'2': 'bad'}), None, None, 5, NOW)
    assert row['latestReleaseDate'] is row['daysSinceLastRelease'] is None
    assert not row['recentReleases']


async def batch(options, handler):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return [row async for row in m.collect(options, client)]


def test_scoped_partial():
    urls = []
    def handler(req):
        url = str(req.url)
        urls.append(url)
        if 'last-month' in url:
            return httpx.Response(404)
        return httpx.Response(200, json=JS if 'registry' in url else {'downloads': 10})
    row, = run(batch({'packages': ['npm:@org/sdk']}, handler))
    assert len(urls) == 3 and all(url.endswith('/@org%2Fsdk') for url in urls)
    assert row['downloadsLastWeek'] == 10 and row['downloadsLastMonth'] is None
    assert not row['downloadStatsAvailable']


@pytest.mark.parametrize('code,data,expected', [(404, {}, (None, None)), (429, {}, (None, None)),
    (200, {'data': None}, (None, None)), (200, {'data': {'last_week': 0}}, (0, None)),
    (200, {'data': {'last_week': 4, 'last_month': 7}}, (4, 7))])
def test_stats(code, data, expected):
    def handler(req):
        if req.url.host == 'pypi.org':
            return httpx.Response(200, json=PY)
        return httpx.Response(code, json=data)
    with patch('main.asyncio.sleep', new_callable=AsyncMock):
        row, = run(batch({'packages': ['x']}, handler))
    assert (row['downloadsLastWeek'], row['downloadsLastMonth']) == expected
    assert row['downloadStatsAvailable'] == (None not in expected)


def test_missing_and_cap():
    handler = Mock(side_effect=[httpx.Response(404), httpx.Response(200, json={'info': {}}),
                                httpx.Response(200, json=PY)])
    row, = run(batch({'packages': ['a', 'b', 'c', 'd'], 'maxResults': 1, 'includeDownloads': False}, handler))
    assert row['packageName'] == 'c' and handler.call_count == 3


@pytest.mark.parametrize('code', [429, 500, 502, 503, 504, None])
def test_retry(code):
    first = httpx.Response(code, headers={'Retry-After': '3'}) if code else httpx.ReadTimeout('timeout')
    client = AsyncMock()
    client.get.side_effect = [first, httpx.Response(200, json={'ok': True})]
    with patch('main.asyncio.sleep', new_callable=AsyncMock) as sleep:
        assert run(m.fetch(client, 'url')) == {'ok': True}
        sleep.assert_awaited_once_with(3 if code else 1)


def test_exhaustion():
    client = AsyncMock()
    client.get.return_value = httpx.Response(503)
    with patch('main.asyncio.sleep', new_callable=AsyncMock):
        assert run(m.fetch(client, 'url')) == {} and client.get.await_count == 3


@pytest.mark.parametrize('model,count,limit,pushed,charges', [
    (None, 0, True, 2, 0), ('FREE', 0, True, 2, 0), ('PRICE_PER_DATASET_ITEM', 0, True, 2, 0),
    ('PAY_PER_EVENT', 0, True, 0, 1), ('PAY_PER_EVENT', 1, True, 1, 1), ('PAY_PER_EVENT', 1, False, 2, 2)])
def test_charging(model, count, limit, pushed, charges):
    actor = Mock(charge=AsyncMock(), push_data=AsyncMock())
    actor.get_charging_manager().get_pricing_info().pricing_model = model
    actor.charge.return_value = SimpleNamespace(charged_count=count, event_charge_limit_reached=limit)
    async def rows():
        for eco in ('npm', 'pypi'):
            yield {'ecosystem': eco, 'packageName': 'x'}
    run(m.deliver(actor, rows()))
    assert actor.push_data.await_count == pushed and actor.charge.await_count == charges
    assert len({c.kwargs['idempotency_key'] for c in actor.charge.await_args_list}) == charges
    assert all(c.args == ('package-analyzed',) for c in actor.charge.await_args_list)
