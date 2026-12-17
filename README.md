# Opportunity scan

A standard-library program that searches two public federal opportunity APIs, stores the responses locally, and scores them from a profile you write.

It calls:

- SAM.gov Get Opportunities, `GET https://api.sam.gov/opportunities/v2/search`
- Grants.gov Search, `POST https://api.grants.gov/v1/api/search2`, plus the synopsis fetch

Python 3.11 or newer is enough. There is nothing to install.

## Start

```bash
chmod +x scan
cp config/profile.example.toml config/profile.toml
cp .env.example .env
# Put the SAM.gov public API key in .env as SAM_API_KEY=
./scan status
./scan grants
./scan contracts --days 30 --limit 25
./scan report
```

`./scan status`, `./scan rescore`, `./scan report`, `./scan show`, and `./scan register` do not call the network. `./scan grants` does. `./scan contracts` and `./scan doctor` do, and they need the key.

The example profile is a placeholder. Its organization name is "Example Organization", its NAICS list is empty, and its themes are the words `software` and `research`. Copy it to `config/profile.toml` and replace those terms before you treat a score as a decision. `config/profile.toml` is gitignored, so a filled-in identity stays on the machine.

## Commands

| Command | What it does |
|---|---|
| `status` | Profile path, organization name, redacted key, today's budget, cache, and record counts |
| `doctor` | One-record probe of each URL in `sam_base_candidates`. Each probe spends a SAM.gov request |
| `grants` | Keyword search on Grants.gov. Needs no key |
| `contracts` | NAICS search, then a title search, on SAM.gov. Needs a key |
| `report` | Ranked Markdown in `reports/`, or `--format console` |
| `rescore` | Apply the current profile to stored records. No network |
| `show <uid>` | One record, its score trace, and any stored description |
| `note <uid>` | Record a local decision |
| `register` | List those decisions |

`contracts` searches each NAICS in `[entity] naics`, then each term in `[contracts] default_titles`. Pass `--naics` or `--title` to override. `--no-titles` skips the title sweep. `--days` is the lookback. The API rejects a span longer than one year, and the command stops before spending a request when `--days` is outside 0–365.

`grants` uses `[grants] default_keywords` unless you pass `--keyword`. The example sets `lane_sweep` and `partner_sweep` to false, so a first run is one keyword search and does not page through the open corpus. Turn a sweep on in the profile only after `funding_categories` and `eligibilities` say which slice you want. `--enrich` fetches the synopsis. Search hits are titles; applicant type and funding category arrive with the synopsis.

On SAM.gov, `--enrich` fetches the notice text. The search field named `description` is a URL, and each fetch spends one more request. `enrich_max` in the profile caps how many of those run.

## Key and budget

Resolution order: `--api-key`, then `$SAM_API_KEY`, then `.env`, then Azure Key Vault when both `SAM_KEYVAULT_NAME` and `SAM_KEYVAULT_SECRET` are set. The key is added to the SAM.gov request and left out of the cache key. Status prints a shortened form, first four and last four characters. Error text has the key removed. The key is sent only to an `https` host named by `sam_base` or `sam_base_candidates`, and `api.sam.gov` is always allowed. A description link on any other host is refused before the request.

SAM.gov documents a daily allowance that depends on the account role: 10 requests for a personal key, 1,000 with an entity role, and 10,000 for a system account. The API does not return the allowance in a header. The example sets `sam_daily_requests` to 10. Raise it only to the allowance on the key you hold. A response of HTTP 429 stops the run. Grants.gov does not use this key; `grants_daily_requests` is a local cap.

Responses stay in `data/sam.db` for `cache_ttl_hours` (72 in the example). A later run reuses them and does not spend budget. `--refresh` bypasses the cache.

An empty HTTP 404 from SAM.gov usually means the key is missing or not yet active. The gateway fails closed that way. `./scan doctor` probes the configured base URLs.

## What stays local

| Path | Why |
|---|---|
| `config/profile.toml` and its backups | Your organization, NAICS, themes, and weights |
| `.env`, `.env.*`, `*.env` | The API key |
| `data/` | Cache, budget meter, scored records, decisions |
| `reports/` | Generated rankings |

`.gitignore` already lists those paths. This directory is a working copy of the scanner. The example profile, the docs, and the program are the part meant to be read on their own.

Scores are a trace of the rules in the profile. They are not an eligibility determination. See [docs/configuration.md](docs/configuration.md) for the rule file and [docs/api.md](docs/api.md) for the two HTTP calls.

## License

Released under the MIT License. See [LICENSE](LICENSE).
