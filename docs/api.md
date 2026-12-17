# APIs this program calls

Two public endpoints. Search results are cached in `data/sam.db`. The SAM.gov key is sent as a query parameter and is not part of the cache key.

Official references:

- SAM.gov Get Opportunities: <https://open.gsa.gov/api/get-opportunities-public-api/>
- Grants.gov search and fetch: <https://grants.gov/> (the REST paths below are what `./scan grants` posts)

## SAM.gov opportunities

```
GET https://api.sam.gov/opportunities/v2/search
```

Required query parameters:

| Parameter | Value |
|---|---|
| `api_key` | The public API key. The client adds it. You do not put it in the profile |
| `postedFrom` | `MM/dd/yyyy` |
| `postedTo` | `MM/dd/yyyy`. The span cannot exceed one year |

Filters the scanner sends when you ask for them:

| Parameter | Meaning |
|---|---|
| `ncode` | One NAICS code |
| `ptype` | Comma-separated notice-type codes |
| `title` | Title keyword |
| `state` | Two-letter state, when a caller passes it to `sam_opps.search` |
| `limit` | Page size. The client caps this at 1000 |
| `offset` | Page start |

Notice-type codes the profile can weight:

| Code | Notice |
|---|---|
| `o` | Solicitation |
| `p` | Presolicitation |
| `k` | Combined synopsis/solicitation |
| `r` | Sources sought |
| `s` | Special notice |
| `a` | Award notice |
| `u` | Justification |
| `g` | Sale of surplus property |
| `i` | Intent to bundle (DoD-funded) |

The response carries `totalRecords` and `opportunitiesData[]`. Fields kept on the local record include `noticeId`, title, solicitation number, posted date, response deadline, NAICS, set-aside, organization path, place of performance, points of contact, `uiLink`, resource links, and `description`.

`description` is a URL, not the notice text. `./scan contracts --enrich` fetches that URL with the same key. That is a second metered request per notice. The client merges parameters into the query component. A `#fragment` on the description URL stays a fragment, and the key is never appended after it.

The key is attached only when the URL is `https` and its host is `api.sam.gov` or a host named by `sam_base` or `sam_base_candidates`. `fetch_description` checks the description link before the request, and every SAM.gov call checks again. A redirect is followed only when the new host is on that same list. Network errors print the URL with the key value replaced.

The API returns the notice type as a name such as "Solicitation". `oppscan/sources/sam_opps.py` maps that name back to the single-letter code above. Stored contract ids look like `contract:{noticeId}`.

### Key failures

A missing or invalid key comes back as an empty HTTP 404, not 401 or 403. Check the key, then run `./scan doctor`, before changing `sam_base`.

HTTP 429 means the daily allowance is spent. The client backs off and retries twice, then stops. HTTP 503 uses the same backoff. The published allowances are 10 requests a day for a personal key, 1,000 with an entity role, and 10,000 for a system account. Set `[budget] sam_daily_requests` to the allowance on your key. The example uses 10.

`./scan doctor` sends `limit=1` over the last seven days to each entry in `sam_base_candidates`. The example lists `https://api.sam.gov` and `https://api.sam.gov/prod`. Each probe spends one request and is not reused from cache.

## Grants.gov

```
POST https://api.grants.gov/v1/api/search2
Content-Type: application/json
```

```json
{
  "keyword": "software",
  "rows": 25,
  "startRecordNum": 0,
  "oppStatuses": "forecasted|posted",
  "fundingCategories": "",
  "eligibilities": "",
  "sortBy": "openDate|desc"
}
```

No API key. The body returns `hitCount` and `oppHits[]` with id, number, title, agency, open date, and close date. There is no description in the search hit. Stored grant ids look like `grant:{id}`, and the public page is `https://grants.gov/search-results-detail/{id}`.

Synopsis:

```
POST https://api.grants.gov/v1/api/fetchOpportunity
{"opportunityId": 123456}
```

`./scan grants --enrich` calls this. `data.synopsis` supplies the HTML description, applicant-type ids, funding-category ids, award ceiling and floor, cost sharing, dates, and the agency contact. The HTML is reduced to text before scoring.

Applicant-type ids used by the example profile:

| Id | Applicant | Example lane |
|---|---|---|
| 23 | Small businesses | direct |
| 99 | Unrestricted | direct |
| 25 | Others | direct |
| 00, 01, 02, 04, 05, 06, 07, 08, 11 | State, local, tribal, and special-district governments | partner |
| 12, 13 | Nonprofits | partner |
| 20 | Private higher education | partner |
| 06 | Public and state higher education | partner |

A search hit has no applicant types yet, so the partner verdict appears after enrichment. Funding category `ST` is Science and Technology and other Research and Development. The example leaves `funding_categories` and `eligibilities` empty and leaves both corpus sweeps off.

## Cache

`Client.fetch` hashes the URL, method, and body. The SAM.gov key is applied after that hash. A hit inside `cache_ttl_hours` returns the stored JSON and does not increment the daily counter. `--refresh` skips the read. The counter resets on the UTC date.
