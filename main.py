"""Collect registry snapshots without installing packages or following publisher links."""
import asyncio
import hashlib
import logging
import re
from datetime import UTC, datetime
from urllib.parse import quote

import httpx
from apify import Actor

EVENT = 'package-analyzed'
USER_AGENT = 'PackageMonitor/1.0 (+https://github.com/rxlee123/pypi-npm-package-monitor)'


def validate(options):
    packages = options.get('packages')
    default = options.get('defaultEcosystem', 'pypi')
    if not isinstance(packages, list) or not packages:
        raise ValueError('Provide a nonempty packages array')
    if default not in ('pypi', 'npm'):
        raise ValueError('defaultEcosystem must be pypi or npm')
    if type(options.get('includeDownloads', True)) is not bool:
        raise ValueError('includeDownloads must be boolean')
    for key, low, high in [('includeRecentReleases', 0, 20), ('maxResults', 1, 500)]:
        value = options.get(key, low)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f'{key} must be an integer from {low} to {high}')
    unique = {}
    for i, value in enumerate(packages):
        if not isinstance(value, str):
            raise ValueError(f'packages[{i}] must be a string')
        prefix, sep, name = value.strip().lower().rpartition(':')
        eco = prefix if sep else default
        if eco == 'pypi' and re.fullmatch(r'[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?', name):
            name = re.sub(r'[-_.]+', '-', name)
        elif eco == 'npm' and len(name) <= 214 and re.fullmatch(
            r'(?:@[a-z0-9~-][a-z0-9._~-]*/)?[a-z0-9~-][a-z0-9._~-]*', name
        ):
            pass
        else:
            raise ValueError(f'Invalid ecosystem or package name at packages[{i}]')
        unique[eco, name] = None
    return list(unique)


async def fetch(client, url):
    for attempt in range(3):
        delay = 2 ** attempt
        try:
            response = await client.get(url)
            if response.status_code == 200:
                result = response.json()
                return result if isinstance(result, dict) else {}
            if response.status_code != 429 and response.status_code < 500:
                return {}
            retry = response.headers.get('retry-after', '')
            if retry.isdigit():
                delay = max(delay, int(retry))
                if delay > 15:
                    return {}
        except httpx.HTTPError:
            pass
        except ValueError:
            return {}
        if attempt < 2:
            await asyncio.sleep(delay)
    return {}


def count(value):
    return value if type(value) is int and value >= 0 else None


async def downloads(client, eco, slug):
    if eco == 'pypi':
        result = await fetch(client, f'https://pypistats.org/api/packages/{slug}/recent')
        data = result.get('data')
        if not isinstance(data, dict):
            return None, None
        return count(data.get('last_week')), count(data.get('last_month'))
    base = 'https://api.npmjs.org/downloads/point'
    week = await fetch(client, f'{base}/last-week/{slug}')
    month = await fetch(client, f'{base}/last-month/{slug}')
    return count(week.get('downloads')), count(month.get('downloads'))


def timestamp(raw):
    if isinstance(raw, str):
        try:
            dt = datetime.fromisoformat(raw)
            return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
        except (ValueError, OverflowError):
            pass
    return None


def health(days, license_id, repo, week):
    age = days if days is not None else 366
    freshness = 40 if age <= 30 else 30 if age <= 90 else 15 if age <= 365 else 0
    velocity = sum(10 for minimum in (1, 1000, 100000) if (week or 0) >= minimum)
    return freshness + 15 * bool(license_id) + 15 * bool(repo) + velocity


def link(value):
    if isinstance(value, dict):
        value = value.get('url')
    if isinstance(value, str):
        value = value.removeprefix('git+').replace('git://', 'https://').removesuffix('.git')
        if re.fullmatch(r'https?://[^\s/@]+(?:/\S*)?', value):
            return value
    return None


def normalize(eco, name, doc, week, month, limit, now):
    if eco == 'pypi':
        meta = doc['info']
        latest = meta['version']
        times = {}
        for version, files in doc['releases'].items():
            dates = [timestamp(f.get('upload_time_iso_8601') or f.get('upload_time'))
                     for f in files if isinstance(f, dict)]
            times[version] = min(filter(None, dates), default=None)
        urls = {k.lower(): v for k, v in (meta.get('project_urls') or {}).items()}
        homepage = link(urls.get('homepage')) or link(meta.get('home_page'))
        repo = next((link(urls[k]) for k in ('repository', 'source', 'source code', 'code', 'github', 'repo')
                     if k in urls and link(urls[k])), None)
        summary = meta.get('summary')
        runtime = meta.get('requires_python')
        deps = meta.get('requires_dist')
        maintainers = None  # PyPI does not expose a verified maintainer roster here.
        registry = f'https://pypi.org/project/{name}/'
    else:
        latest = doc['dist-tags']['latest']
        meta = doc['versions'][latest]
        times = {v: timestamp((doc.get('time') or {}).get(v)) for v in doc['versions']}
        homepage = link(meta.get('homepage') or doc.get('homepage'))
        repo = link(meta.get('repository') or doc.get('repository'))
        summary = meta.get('description') or doc.get('description')
        runtime = meta.get('engines')
        deps = meta.get('dependencies')
        people = doc.get('maintainers')
        maintainers = len(people) if isinstance(people, list) else None
        registry = f'https://www.npmjs.com/package/{name}'
    license_id = meta.get('license_expression') or meta.get('license') or doc.get('license')
    if isinstance(license_id, dict):
        license_id = license_id.get('type')
    license_id = license_id.strip()[:256] if isinstance(license_id, str) else None
    if not license_id or license_id.upper() in ('UNKNOWN', 'UNLICENSED'):
        license_id = None
    if not latest:
        raise ValueError('Missing latest version')
    date = times.get(latest)
    days = max(0, (now - date).days) if date else None
    dated = sorted(((d, v) for v, d in times.items() if d), reverse=True)
    return dict(ecosystem=eco, packageName=name, latestVersion=latest,
                latestReleaseDate=date.isoformat() if date else None, daysSinceLastRelease=days,
                totalReleases=len(times), recentReleases=[dict(version=v, releasedAt=d.isoformat())
                                                        for d, v in dated[:limit]],
                license=license_id, summary=summary, homepageUrl=homepage, repositoryUrl=repo,
                maintainersCount=maintainers, requiresPythonOrEngines=runtime,
                dependenciesCount=len(deps or []), downloadsLastWeek=week, downloadsLastMonth=month,
                downloadStatsAvailable=week is not None and month is not None,
                healthScore=health(days, license_id, repo, week), registryUrl=registry, fetchedAt=now.isoformat())


async def collect(options, client):
    emitted = 0
    for eco, name in validate(options):
        slug = quote(name, safe='@')
        url = (f'https://pypi.org/pypi/{slug}/json' if eco == 'pypi'
               else f'https://registry.npmjs.org/{slug}')
        doc = await fetch(client, url)
        if not doc:
            logging.warning('No metadata for %s:%s', eco, name)
            continue
        stats = await downloads(client, eco, slug) if options.get('includeDownloads', True) else (None, None)
        try:
            row = normalize(eco, name, doc, *stats, options.get('includeRecentReleases', 5), datetime.now(UTC))
        except (KeyError, ValueError, TypeError, AttributeError):
            logging.warning('Incomplete metadata for %s:%s', eco, name)
            continue
        yield row
        emitted += 1
        if emitted >= options.get('maxResults', 50):
            break


async def deliver(actor, rows):
    ppe = actor.get_charging_manager().get_pricing_info().pricing_model == 'PAY_PER_EVENT'
    async for row in rows:
        if ppe:
            key = f"{row['ecosystem']}:{row['packageName']}"
            result = await actor.charge(EVENT, idempotency_key=hashlib.sha256(key.encode()).hexdigest())
            if result.charged_count < 1:
                break
        await actor.push_data(row)
        if ppe and result.event_charge_limit_reached:
            break


async def main():
    async with Actor:
        options = await Actor.get_input() or {}
        async with httpx.AsyncClient(timeout=25, headers={'User-Agent': USER_AGENT}) as client:
            await deliver(Actor, collect(options, client))


if __name__ == '__main__':
    asyncio.run(main())
