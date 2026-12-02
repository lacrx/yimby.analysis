# Agent Instructions

This repo generates advocacy intelligence from structured municipal meeting data. It produces executive summaries, council member housing advocacy profiles, and leadership profiles across agencies. The analytical lens (default: YIMBY/Strong Towns) and jurisdiction are configurable via `config.local.yaml` or SSM Parameter Store.

## Architecture

**Config:** Jurisdiction-specific settings (city name, council roster, advocacy lens, relevance keywords) load from `config.py` — SSM Parameter Store in production, `config.local.yaml` for local dev. Same pattern as `yimby.watchdog`.

**Key files:**
- `config.py` — SSM/YAML config loader (identical to watchdog's)
- `config.local.yaml` — local dev config with figures, keywords, lens (gitignored)
- `config.yaml` — path to watchdog data directory
- `analysis/executive_summaries.py`: yearly governance summaries. It reads the primary city's merged meeting records (finished months only) and compiles a lean ledger: votes, housing actions, fiscal items of $100k or more that name housing, legal flags on state housing law, and named dissent. It drops quotes, comments, litigation listings and packet background. Each quarter's ledger goes to `claude -p` on Sonnet with no knowledge context, as a factual brief cached in `ledger-cache/`. A brief is reused while its `.inputs` hash of the exact ledger text matches, so a change the ledger filters out costs no call. Only the year and overall steps use Opus and the knowledge articles
- `scripts/monthly-summaries` — the cron entry point: `30 5 2 * *` on workhorse, after the watchdog's nightly run and its 1st-of-month APR refresh. Checks every year and the overall summary, but sends only changed chunks to `claude -p`; log in `output/summaries-cron.log`. The crontab line is not in any repo, so check `crontab -l` before assuming it runs
- `analysis/leadership_profiles.py` — per-official profiles with grading
- `analysis/council_member_summaries.py` — council-specific profiles
- `analysis/score_records.py` — deterministic scoring of meeting records

## Related Projects
- `yimby.watchdog`: upstream pipeline — scrapes agendas, transcribes video, extracts structured JSONL. This repo reads from watchdog's `data/` directory via `config.yaml → watchdog_data`
- `stoside.data`: municipal fiscal intelligence, budget/CIP/vote history

## Knowledge Base

Two upstream KB repos provide policy and engineering context. Both are fetched via `gh api` — never cloned. One command per file.

```
gh api repos/lacrx/{repo}/contents/{path} -H "Accept: application/vnd.github.raw+json"
```

**Discovery flow:** Fetch `QUICK-REF.md` → find matching row → fetch linked article/skill. If no match, try `TOPIC-INDEX.md`. If still no match, note "not covered in KB" and continue.

- **`lacrx/policy-knowledge-docs`** — 21 policy articles covering CA housing law, housing advocacy, international housing models, land use analysis, fiscal policy, building safety, transportation, and PRA strategy. Skills: `draft-pra-request`, `fetch-policy-bundle`, `evaluate-crash-study`.
- **`lacrx/agent-knowledge-docs`** — AWS deployment, Fargate, SDK patterns, testing. Skills: `scaffold-fastapi`, `provision-fargate-task`, etc. Fetch for infrastructure work only.

**For Claude Code sessions:** invoke `/policy-context` — it walks you through the discovery flow and tells you which articles to fetch based on the task.

**For analysis scripts:** a local cache in `knowledge/<topic>/` is maintained by `sync_knowledge.py` (auto-discovers from QUICK-REF.md). `load_analysis_context()` in `lib/civic_utils.py` loads cached articles into LLM system context. Pass `topics=` to filter by directory; `skill_names=["ca-housing-law"]` adds the watchdog intel feed, which is off by default because it stopped updating on 2026-06-28. Run `python3 sync_knowledge.py` to refresh.

## Analytical Framework

All analysis in this repo follows a single doctrine: **ACTIONS OVER WORDS**.

### Scoring System
- **Strong Pro-Housing (+2)**: remove/raise density caps, eliminate parking minimums, legalize missing middle by-right, approve housing projects (market-rate OR affordable), support state preemption (SB 9/10/35)
- **Moderate Pro-Housing (+1)**: inclusionary zoning requirements, tenant protections (relocation assistance, just-cause eviction, rent stabilization), streamline discretionary approvals, transit-oriented density
- **Anti-Housing (-1)**: maintain parking requirements 1+ space/unit, cite "community character" against density, oppose state mandates under "local control"
- **Strong Anti-Housing (-2)**: add/maintain density caps, vote AGAINST housing projects, weaponize inclusionary rates as poison pill against specific compliant projects, weaponize CEQA against housing

### Grade Scale (by net score)
A: +10 or higher | B: +5 to +9 | C: 0 to +4 | D: -1 to -9 | F: -10 or lower

### Critical Analytical Distinctions
- Tenant protections are genuinely pro-housing. Score them +1 individually. Never penalize tenant protection votes.
- Supply skepticism is a PATTERN-level assessment: a member who ONLY does tenant protections and NEVER approves projects is noted as incomplete, but individual tenant votes stay positive.
- Inclusionary weaponization: voting to raise citywide inclusionary rates = pro-housing (+1). Demanding a specific compliant project exceed existing requirements as grounds for denial = anti-housing (-2). The test: did they cite inclusionary shortfall to DENY a project that met existing rules?
- Both market-rate and affordable housing add supply. Blocking either is anti-housing.

## Research-First Rule

For any question about policy, transportation, housing, advocacy strategy, or social science: always check sources before answering. Never answer from model knowledge alone.

1. Check `policy-knowledge-docs` KB first (`gh api repos/lacrx/policy-knowledge-docs/contents/QUICK-REF.md -H "Accept: application/vnd.github.raw+json"`, find matching row, fetch that article)
2. Web search to deepen what KB informed you of
3. Only then synthesize an answer with citations

Model knowledge is for framing and synthesis, not the primary source.

## Anti-Hallucination Rules

These are hard constraints, not guidelines:

1. **NEVER invent names.** Only name individuals who appear BY NAME in source data. If a vote record lacks individual names, say "individual votes not documented." Hallucinating names is worse than leaving a gap.
2. **NEVER invent votes, meetings, or actions.** Every claim must trace to source data. If the record is thin, say so.
3. **NEVER fill gaps with plausible guesses.** A thin record should produce a thin profile with a caveat, not a complete-sounding profile with fabricated detail.
4. When generating profiles or summaries, include this constraint in every prompt to the LLM.

## Data Flow

```
watchdog/data/structured/meetings-combined.jsonl  →  leadership_profiles.py
watchdog/data/structured/meetings/*.json          →  executive_summaries.py (quarterly ledger)
watchdog/data/structured/all-records.jsonl         →  council_member_summaries.py
watchdog/.claude/skills/ca-housing-law/            →  load_analysis_context(skill_names=...) (intel feed, stale, off by default)
```

**Etrakit filing data** (distinct from meeting records):
```
watchdog/data/oceanside/permits/etrakit-projects-{year}.jsonl  — discretionary project applications (RD, DB, CUP, etc.)
watchdog/data/oceanside/permits/etrakit-permits-{year}.jsonl   — building permits
```
Each row has `project_no`, `applied` (date), `address`, `description`, `apn`, `status`. These are the authoritative source for when discretionary applications were filed — `all-records.jsonl` only captures projects after they reach a hearing body. Use etrakit files for filing volume analysis, policy impact measurement, and pipeline tracking. Etrakit does NOT capture ministerial approvals (ADUs, SB 9 lot splits, by-right small projects) — those appear only in building permits or HCD APR data.

**HCD APR data**:
```
watchdog/data/hcd-apr-tablea.csv                               — statewide APR Table A (384K rows)
watchdog/data/reference/hcd-apr-oceanside.json                 — Oceanside-specific APR reference
```
APR Table A has `APP_SUBMIT_DT`, unit counts by income category, `UNIT_CAT` (ADU/SFD/2-4/5+), and application status. Covers 2018-2025 (2026 APR due April 2027). APR captures ALL unit types including ministerial (ADUs, by-right), so totals will exceed etrakit discretionary counts. Current-year ministerial counts are unknown until APR is filed (April of following year).

**Geographic boundaries**:
```
watchdog/data/d-district-zoning.geojson                        — official D-District (Downtown) zoning boundary
```
GeoJSON with 36 polygons for subdistricts D-1 through D-14. Use this for downtown geographic filtering — do NOT guess from street names. Cross-reference etrakit APNs or APR lat/lon coordinates against this boundary using shapely point-in-polygon.

### Data source hierarchy for filing questions
1. **"When was X filed?"** → etrakit `applied` date or APR `APP_SUBMIT_DT`
2. **"How many discretionary filings?"** → etrakit-projects-{year}.jsonl (RD/DB prefixes)
3. **"How many total units filed?"** → HCD APR Table A (includes ministerial). Current year unavailable until April next year.
4. **"Is X in downtown?"** → d-district-zoning.geojson point-in-polygon, not street name matching
5. **"What happened at a hearing?"** → all-records.jsonl (meeting records). Never use this to determine filing dates.

Scripts read from watchdog via `config.yaml → watchdog_data`. They do NOT write back to watchdog.

## LLM Call Modes

All analysis scripts support two modes:
- `--mode local`: uses `claude -p` (subscription, $0 marginal cost). Default for most scripts.
- `--mode api`: uses Claude API via `anthropic` SDK. Costs money. Use for batch runs or when `claude -p` is unavailable.

Both modes inject knowledge articles via `load_analysis_context()`, except the executive-summary ledger step, which compiles facts and runs without them. `score_records.py` and `council_member_summaries.py` pass `topics=HOUSING_TOPICS` (the four topics the grading doctrine draws on); executive summaries and leadership profiles load all topics, because they cover transport, budget and regional bodies. The intel feed is off by default.

## Working With Analysis Scripts

When modifying analysis scripts:
- Preserve the anti-hallucination constraints in every LLM prompt
- Preserve the ACTIONS OVER WORDS doctrine in grading prompts
- Test prompt changes against real data — the structured JSONL has real vote records with real names
- Jurisdiction-specific values (city names, officials, keywords) come from `config.py` — never hardcode them
- Known figures and agency group labels are in `config.local.yaml` under `figures/`
- Relevance keywords are in `config.local.yaml` under `analysis/relevance_keywords`
- Change detection via content hashing (`leadership_profiles.py`) avoids re-running unchanged profiles — respect this optimization
