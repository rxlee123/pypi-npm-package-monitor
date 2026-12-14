# PyPI & npm Package Health, Releases & Downloads Monitor

Compare Python and JavaScript packages in one Apify dataset. Schedule recurring runs and compare snapshots by `ecosystem` and `packageName` to spot releases, stale projects and changes in download activity. This Actor reads public JSON APIs without downloading or executing package code. No registry credentials are required.

## Input

```json
{
  "packages": ["pypi:mcp", "fastapi", "pypi:pydantic", "npm:@modelcontextprotocol/sdk", "npm:zod"],
  "defaultEcosystem": "pypi",
  "includeDownloads": true,
  "includeRecentReleases": 5,
  "maxResults": 50
}
```

Only `packages` is required. Use `pypi` or `npm` as the default for plain names. The Actor lowercases names, normalizes Python separators, removes duplicate ecosystem/name pairs, and preserves first occurrence order. Use current lowercase npm names. Version pins, URLs and invalid names fail validation. `maxResults` caps successful rows at 1–500. Set `includeRecentReleases` to 0–20. Set `includeDownloads` to false for metadata only. Defaults match the example.

## Interpreting a row

- `latestVersion` follows PyPI's info version or npm's latest tag. `latestReleaseDate` uses the first file upload for that PyPI version or npm's version timestamp. `daysSinceLastRelease` counts full days at `fetchedAt` in UTC. Unknown dates are null.
- `totalReleases` counts registry version keys, including any empty PyPI release entries. `recentReleases` lists dated versions newest first, with `version` and `releasedAt`. Prereleases can be newer than the latest stable version.
- `license` uses a declared expression or license field (up to 256 characters). `summary`, `homepageUrl`, `repositoryUrl`, `registryUrl` and `requiresPythonOrEngines` describe the package. Runtime requirements are a Python string or npm engines object. `maintainersCount` is null for PyPI because its JSON API lacks an authoritative roster. `dependenciesCount` counts Python requires-dist entries including conditional extras, or npm dependencies keys. Missing dependencies count as zero.
- `downloadsLastWeek` and `downloadsLastMonth` use the providers' recent windows. `downloadStatsAvailable` is true only when both counts exist. A missing count stays null, including when stats are disabled. A reported zero stays zero. Downloads include automation and repeat installs. Provider windows, caching and counting methods differ.

## Health score (0–100)

Add 40 points for a latest release within 30 days, 30 for 31–90 days, 15 for 91–365 days, otherwise zero. Add 15 each for a license (excluding UNKNOWN and UNLICENSED) and a recognized repository link. Add 10 for each weekly download threshold reached (1, 1,000 and 100,000). Missing signals earn zero, so disabling downloads caps the score at 70. This heuristic favors popular and recently released software. A mature stable project may score low. Verify security, maintenance and licensing independently.

## Sources and limits

[PyPI JSON](https://docs.pypi.org/api/json/) and the [npm registry](https://registry.npmjs.org/) supply metadata. [PyPI Stats](https://pypistats.org/api/) is a separate public statistics service. npm counts come from [npm downloads](https://github.com/npm/registry/blob/main/docs/download-counts.md). Requests are sequential, with up to three attempts for transient errors. Long retry delays stop that lookup. Unavailable metadata skips a package. Unavailable statistics preserve the row. Use modest batches and avoid frequent repeated stats queries. No history is stored across runs by the code.

The proposed pay-per-event configuration is $0.003 per `package-analyzed` row including rows with incomplete stats. Charging runs only under active PAY_PER_EVENT pricing. Check the live listing for actual terms.

## Local development

Use Python 3.12, run `pip install -r requirements.txt pytest` and `python -m pytest -q`. For a live run put the input JSON in `storage/key_value_stores/default/INPUT.json` and run `python main.py`. Inspect `storage/datasets/default/`. MIT licensed.

[RannyX on Apify](https://apify.com/rannyx) · [Live data monitors](https://rxlee123.github.io/#apify) · [7-in-1 Developer Suite ($49)](https://rxlee3.gumroad.com/l/memccg)
