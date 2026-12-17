# Configuration

The program reads `config/profile.toml` when that file exists, and `config/profile.example.toml` otherwise. Pass `--profile path` to use another file. `--db path` chooses the SQLite file. The default database is `data/sam.db`.

Copy the example, then edit the copy:

```bash
cp config/profile.example.toml config/profile.toml
```

The example is there so the program runs. Its legal name is "Example Organization". Its NAICS list is empty. Its themes match the words software and research. Its only title term and grant keyword are `software`. Those are stand-ins. A score from the example says that a notice contains those words. It does not describe a real organization.

Filled identity, the API key, the database, and generated reports stay out of a shared tree. `.gitignore` lists `config/profile.toml`, `.env`, `data/*`, and `reports/*`.

## Sections

### `[entity]`

`legal_name` is printed by `status` and written at the top of a report. `naics` is the list `./scan contracts` searches, one request per code. `naics_primary` adds the primary-NAICS weight when a notice carries that code. `psc` adds the classification weight. Leave them empty until you have real codes, and pass `--naics` or `--title` when you want a contract search before that.

### `[api]`

`sam_base` and `grants_base` are the origins the client joins to the documented paths. `sam_base_candidates` is the list `./scan doctor` probes. `user_agent` defaults to `opportunity-scan/0.1`. `timeout_seconds` is the socket timeout.

### `[budget]`

`sam_daily_requests` is the local stop for SAM.gov. The example uses 10, the smallest published personal allowance. `grants_daily_requests` is a local cap on Grants.gov calls. `cache_ttl_hours` is how long a stored response is reused. `enrich_max` caps SAM.gov description fetches in one run. `grants_enrich_max` caps synopsis fetches.

### `[verdict]` and `[weights]`

`pursue` and `watch` are the score cutoffs. The scorer clamps the total to 0–100, then:

1. An ineligible set-aside, or a disqualifier pattern, forces the verdict `disqualified`.
2. A grant whose applicant types meet the partner list and miss the direct list is `partner`.
3. A score at or above `pursue` is `pursue`. At or above `watch` is `watch`. Anything lower is `pass`.
4. When no theme matched, the score is capped at `no_theme_ceiling` before those bands are applied.

Weights:

| Key | Added when |
|---|---|
| `naics_primary` | The notice NAICS equals `naics_primary` |
| `naics_secondary` | The notice NAICS is in `naics` and is not the primary |
| `psc_match` | The notice PSC is in `psc` |
| `theme_cap` | Maximum points from theme weights combined |
| `theme_bonus_3`, `theme_bonus_5` | At least three, or five, distinct themes matched |
| `agency_cap` | Maximum agency-affinity points |
| `grants_rd_category` | An enriched grant has funding category `ST` |
| `grants_direct_applicant` | An enriched grant includes a direct applicant type |
| `no_theme_ceiling` | Cap used when zero themes matched |

Deadline adjustments are fixed in the scorer: closed notices lose 25, a due date inside 10 days loses 8, 11–21 days adds 2, 22–120 days adds 6, and a longer lead adds 3.

### `[[themes]]`

Each theme has `name`, `weight`, and `patterns`. Patterns are case-insensitive regular expressions, matched once against the title plus the description. The theme contributes its weight once. Further themes past `theme_cap` are recorded at zero points so the trace still shows them.

Replace the example themes. A pattern that is too broad (`research`, `study`, `software`) will mark a large share of the public corpus.

### `[agencies]`

Keys are matched as case-insensitive substrings of the agency name and agency code. The highest matching weight is kept, then capped by `agency_cap`. The example key `example agency` matches nothing in a real feed until you replace it.

### `[notice_types]`

Map of notice-type code to points. See [api.md](api.md) for the letters. Unknown codes add nothing.

### `[setasides.eligible]` and `[setasides.ineligible]`

Eligible values are points. Ineligible values are the reason stored on the signal, and the verdict becomes `disqualified`. Codes are the SAM.gov `typeOfSetAside` values. The example marks total small business (`SBA`) and partial small business (`SBP`) as eligible, and lists the other common socioeconomic set-asides as ineligible. Delete a code from the ineligible table when the organization holds that certification.

### `[[disqualifiers]]`

`name`, `reason`, and `patterns`. A hit subtracts 30 and sets the verdict to `disqualified`. The record stays in the database. `./scan report --show-disqualified` includes it. `scope = "title"` matches the title only, so a description that happens to use the same word does not disqualify the notice.

### `[[frictions]]`

`name`, `penalty`, `note`, and `patterns`. A hit subtracts `penalty` and keeps the record. Use this for requirements that raise cost or lead time, such as past performance or a clearance, when those requirements do not by themselves remove the notice from consideration.

### `[grants]`

`default_keywords` is what `./scan grants` searches when you do not pass `--keyword`. The example contains one keyword, `software`.

`funding_categories` and `eligibilities` are sent on that search. Empty means the API is not filtered. `ST` is the science-and-technology category. Eligibility ids are documented in [api.md](api.md). `./scan grants --all-categories` and `--any-eligibility` clear those filters for one run.

`lane_sweep` pages through the filtered corpus with an empty keyword, up to `lane_max` hits. `partner_sweep` does the same with `partner_categories` and `partner_eligibilities`. Both are false in the example. Turn them on only after the filters describe a slice you are willing to download. A keyword you pass on the command line skips both sweeps, so one explicit search stays one request.

`direct_applicant_types` and `partner_applicant_types` are read at score time from the enriched synopsis. They do not filter the search by themselves. Keep the search filters aligned with the types you are willing to score, or the search will hide notices the scorer would have called a partner.

### `[contracts]`

`default_ptypes` is the notice-type filter. The example uses sources sought, presolicitation, combined synopsis, and solicitation (`r`, `p`, `k`, `o`). `default_titles` is a second pass with no NAICS filter. A NAICS registration does not limit which notices exist, so the title pass is how a term is found outside the codes listed on the profile. The example title is `software`. Replace it.

## After an edit

`./scan rescore` rewrites stored scores from the current profile and does not call either API. `./scan report` writes `reports/<date>-<kind>.md`. Reports are gitignored because they quote notice text and your profile's name.

`./scan note <uid> --decision pursue --why "..."` stores a decision beside the record. `./scan register` lists them. Decisions are local notes. The APIs are not updated.
