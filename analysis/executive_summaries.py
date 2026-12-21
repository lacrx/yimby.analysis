#!/usr/bin/env python3
"""Generate executive summaries by year from a lean quarterly ledger of the city's meetings.

Usage:
    python executive_summaries.py                              # claude -p + quarterly ledger ($0)
    python executive_summaries.py --mode api                   # Claude API + quarterly ledger ($)
    python executive_summaries.py --source jsonl               # per-record JSONL (more detail, more tokens)
"""

import argparse
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "lib"))
ENV_FILE = REPO_ROOT / ".env"
if ENV_FILE.exists():
    for line in ENV_FILE.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

from civic_utils import claude_local_call, all_meetings_dirs, watchdog_data_dir, load_scored_records, load_analysis_context, load_etrakit_stats, format_etrakit_for_prompt, load_downtown_apr_stats, format_downtown_apr_for_prompt
sys.path.insert(0, str(REPO_ROOT))
import config

WATCHDOG_DATA = watchdog_data_dir()
SUMMARIES_DIR = WATCHDOG_DATA / "summaries"
STRUCTURED_DIR = WATCHDOG_DATA / "structured"
MERGED_DIR = STRUCTURED_DIR / "meetings"
MONTHLY_DIR = STRUCTURED_DIR / "monthly"
OUTPUT_DIR = REPO_ROOT / "output" / "executive-summaries"

MODE = "api"  # set by main()
SCORED_DATA = {}  # set by main() — pre-computed scores from score_records.py
ETRAKIT_DATA = {}  # set by main() — per-year etrakit filing/permit stats
APR_DATA = {}  # set by main() — downtown vs rest-of-city APR filing stats
CITY_OVERRIDE = None  # set by main() when --agency is used
client = None  # initialized only in API mode


def _city_name():
    return CITY_OVERRIDE or config.get("identity/primary_city", "the jurisdiction")


SKILLS_CONTEXT = load_analysis_context()


# The quarterly ledger step compiles facts; it needs no knowledge context and no
# Opus. Only `claude -p` takes this; API mode keeps its one model.
LEDGER_MODEL = "sonnet"


def call_claude(prompt, max_tokens=2000, system=None, timeout=600, model=None):
    """Route to API or local based on MODE."""
    sys_ctx = system if system is not None else SKILLS_CONTEXT
    if MODE == "local":
        return claude_local_call(prompt, system=sys_ctx, timeout=timeout, model=model)
    else:
        from civic_utils import claude_api_call
        response = claude_api_call(
            client,
            model="claude-opus-4-6",
            max_tokens=max_tokens,
            system=sys_ctx,
            messages=[{"role": "user", "content": prompt}],
        )
        return response.content[0].text


def load_summaries_by_year():
    """Load prose summaries grouped by year and body."""
    meeting_info = {}
    for meetings_dir in all_meetings_dirs():
        for mdir in meetings_dir.iterdir():
            mf = mdir / "meeting.json"
            if not mf.exists():
                continue
            m = json.loads(mf.read_text())
            date = m.get("date", "")
            body = m.get("body", m.get("EventBodyName", ""))
            year = None
            for fmt in ["%m/%d/%Y", "%Y-%m-%d"]:
                try:
                    dt = datetime.strptime(
                        date.split("T")[0] if "T" in date else date, fmt
                    )
                    year = dt.year
                    break
                except ValueError:
                    pass
            meeting_info[mdir.name] = {"date": date, "body": body, "year": year}

    by_year = defaultdict(lambda: defaultdict(list))
    for sf in sorted(SUMMARIES_DIR.glob("*-summary.md")):
        mid = sf.stem.split("-")[0]
        info = meeting_info.get(mid, {})
        year = info.get("year")
        body = info.get("body", "Unknown")
        if year:
            by_year[year][body].append(
                {"date": info.get("date", ""), "content": sf.read_text()}
            )
    return by_year


def load_jsonl_by_year(agency_filter=None):
    """Load structured JSONL records grouped by year and body.

    agency_filter: if set, only include records whose agency field contains this string (case-insensitive).
    """
    jsonl_path = STRUCTURED_DIR / "all-records.jsonl"
    if not jsonl_path.exists():
        print(f"JSONL not found: {jsonl_path}")
        print("Run extract_structured.py first, or use --source prose")
        sys.exit(1)

    by_year = defaultdict(lambda: defaultdict(list))
    with open(jsonl_path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            if agency_filter:
                agency = str(record.get("agency", "") or "")
                if agency_filter.lower() not in agency.lower():
                    continue
            date = record.get("date", "")
            body = record.get("body") or "Unknown"
            year = None
            if date:
                try:
                    year = int(date[:4])
                except (ValueError, IndexError):
                    pass
            if year:
                by_year[year][body].append(record)

    return by_year


def load_city_meetings_by_year(city, today=None):
    """Merged meeting records for one city, grouped by year, finished months only.

    The monthly digest mixes every agency into one record, so a prompt about one
    city carried all sixteen. Per-meeting records keep the meeting date, which the
    ledger needs to tell a vote taken from one recounted. The current month is
    left out: it holds a few days of minutes and agendas for meetings not yet held.
    """
    if not MERGED_DIR.exists():
        print(f"Merged meetings not found: {MERGED_DIR}")
        print("Run the watchdog's meeting_merge.py first, or use --source jsonl")
        sys.exit(1)
    cutoff = (today or date.today()).strftime("%Y-%m")
    needle = city.lower()
    by_year = defaultdict(list)
    for jf in sorted(MERGED_DIR.glob("*.json")):
        try:
            r = json.loads(jf.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        d = str(r.get("date") or "")
        if needle not in str(r.get("agency") or "").lower():
            continue
        try:
            datetime.strptime(d[:10], "%Y-%m-%d")
        except ValueError:
            continue
        if d[:7] >= cutoff:
            continue
        by_year[int(d[:4])].append(r)
    return by_year


_DEFAULT_RELEVANCE_KEYWORDS = {
    "housing", "affordable", "cdbg", "home program", "inclusionary",
    "density", "zoning", "rezoning", "upzone", "land use", "general plan",
    "development", "permit", "entitlement", "subdivision",
    "infrastructure", "capital improvement", "cip", "sewer capacity", "water capacity",
    "transit", "bus", "active transport",
    "sidewalk", "bicycle", "pedestrian", "bike lane", "complete street",
    "parking", "impact fee", "development fee",
    "bond", "measure", "tax increment", "tif",
    "tenant", "rent", "eviction", "relocation", "displacement",
    "rhna",
    "vacancy", "blight", "code enforcement",
}
_config_keywords = config.get("analysis/relevance_keywords", [])
RELEVANCE_KEYWORDS = set(_config_keywords) if _config_keywords else _DEFAULT_RELEVANCE_KEYWORDS


def _is_relevant(text):
    """Check if text contains relevant policy keywords."""
    lower = text.lower()
    return any(kw in lower for kw in RELEVANCE_KEYWORDS)


def _filter_vote(vote):
    """Keep votes about housing/development/infrastructure topics."""
    item = vote.get("item", "")
    return _is_relevant(item) or vote.get("no") or vote.get("result", "").lower() in ("failed", "denied")


def _filter_fiscal(fiscal):
    """Keep fiscal items relevant to housing, infrastructure, or development capacity."""
    return _is_relevant(fiscal.get("description", ""))


def format_records_for_prompt(records, scored_data=None):
    """Format JSONL records as compact text for Claude, filtered to policy relevance.

    When scored_data is provided, annotates records with pre-computed advocacy scores.
    """
    parts = []
    for r in records:
        if r.get("procedural_only"):
            continue
        lines = [f"### {r.get('date', r.get('month', '?'))} — {r.get('doc_type', 'monthly digest')}"]

        mid = str(r.get("meeting_id", ""))
        scored = scored_data.get(mid) if scored_data else None
        if scored:
            lines.append(f"SCORED: {scored.get('advocacy_score', '?')} — {scored.get('advocacy_reason', '')}")
            for ps in scored.get("position_scores", []):
                if ps.get("score", 0) != 0:
                    lines.append(f"  MEMBER: {ps['member']} {ps.get('score', 0):+d} ({ps.get('action_summary', '')[:60]})")

        if r.get("activity_summary"):
            act = r["activity_summary"]
            lines.append(f"Activity: {act.get('total_votes', 0)} votes, {act.get('total_housing_items', 0)} housing items, {act.get('total_legal_flags', 0)} legal flags")
        for v in r.get("votes", []):
            if not _filter_vote(v):
                continue
            vote_line = f"VOTE: {v['item']} → {v['result']}"
            cast = v.get("meeting_date")
            if cast and cast != r.get("date"):
                vote_line += f" [cast {cast}]"
            if v.get("no"):
                vote_line += f" (dissent: {', '.join(v['no'])})"
            lines.append(vote_line)
        for h in r.get("housing_items", []):
            h_line = f"HOUSING: [{h.get('type', '?')}] {h['description']}"
            if h.get("units"):
                h_line += f" ({h['units']} units)"
            if h.get("outcome"):
                h_line += f" → {h['outcome']}"
            if h.get("state_law_flags"):
                h_line += f" ⚠ {', '.join(h['state_law_flags'])}"
            lines.append(h_line)
        for f in r.get("fiscal_items", []):
            if not _filter_fiscal(f):
                continue
            f_line = f"FISCAL: {f['description']}"
            if f.get("amount"):
                f_line += f" (${f['amount']:,.0f})"
            lines.append(f_line)
        for flag in r.get("legal_flags", []):
            lines.append(f"LEGAL: {flag}")
        for cp in r.get("council_positions", []):
            label = cp.get('action') or cp.get('stance', 'unknown')
            lines.append(f"POSITION: {cp['member']} — {label}: {cp.get('evidence', '')}")
        for q in r.get("key_quotes", []):
            lines.append(f"QUOTE: {q}")

        if r.get("planning_projects"):
            pp = r["planning_projects"]
            lines.append(f"FILINGS: {pp.get('total', 0)} discretionary projects filed")
            if pp.get("by_type"):
                lines.append(f"  Types: {', '.join(f'{v} {k}' for k, v in pp['by_type'].items())}")
            for proj in pp.get("projects", []):
                p_line = f"  FILED: {proj.get('project_no', '?')} ({proj.get('type', '?')}): {proj.get('description', '')}"
                if proj.get("address"):
                    p_line += f" @ {proj['address']}"
                lines.append(p_line)

        if r.get("permits"):
            pm = r["permits"]
            lines.append(f"PERMITS: {pm.get('total', 0)} housing permits ({pm.get('estimated_units', '?')} est. units)")
            if pm.get("by_type"):
                lines.append(f"  Types: {', '.join(f'{v} {k}' for k, v in pm['by_type'].items())}")
            for proj in pm.get("projects", []):
                if proj.get("estimated_units", 0) > 1:
                    lines.append(f"  PROJECT: {proj.get('project_name', '?')} ({proj.get('estimated_units', '?')} units, {proj.get('permits_this_month', 0)} permits)")

        if r.get("permits_issued"):
            pi = r["permits_issued"]
            lines.append(f"ISSUED: {pi.get('total', 0)} permits issued ({pi.get('estimated_units', '?')} est. units)")

        if len(lines) > 1:
            parts.append("\n".join(lines))
    return "\n\n".join(parts)


def chunk_records(records, max_chars=120000):
    """Group records into chunks that fit under max_chars when formatted.

    Works for both monthly digests and individual JSONL records.
    """
    chunks = []
    current = []
    current_size = 0
    sort_key = lambda x: x.get("month", x.get("date", ""))
    for r in sorted(records, key=sort_key):
        text = format_records_for_prompt([r])
        size = len(text)
        if size > max_chars:
            if current:
                chunks.append(current)
                current, current_size = [], 0
            chunks.append([r])
            continue
        if current_size + size > max_chars:
            chunks.append(current)
            current, current_size = [], 0
        current.append(r)
        current_size += size
    if current:
        chunks.append(current)
    return chunks


# ── Quarterly ledger: the default year path ─────────────────────────────────
#
# Measured 2026-12-02 on the Oceanside records: of the text the old digest
# formatter produced, votes were 4% and permits under 1%; the rest was quotes,
# closed-session litigation listings, every warrant and change order, and
# housing-element background a packet reprints. 72 of 137 months were cut at
# 150k chars, so what survived was arbitrary. Each line kind below is kept only
# where it can change what the year summary says.

LEDGER_FISCAL_MIN = 100_000
# Fiscal and legal lines must name the housing pipeline itself. The broad
# RELEVANCE_KEYWORDS match by substring ("rent" in "current", "bus" in
# "business", any "measure"), which let through salary steps and pier railings.
_HOUSING_CORE = re.compile(
    r"\b(housing|affordab\w*|inclusionary|in-lieu|density|zon(e|es|ing)|rezon\w*|upzon\w*"
    r"|land use|general plan|specific plan|entitle\w*|subdivision|rhna|tenants?"
    r"|evict\w*|relocation|displace\w*|adus?|jadus?|accessory dwelling|dwelling units?"
    r"|impact fees?|development fees?|cdbg|home program|homeless\w*|parking minimums?"
    r"|lcpa?|local coastal|sb ?\d+|ab ?\d+|haa|housing element)\b", re.I)
# Project actions whose item text names no policy keyword ("Final Map for
# Pacifica Townhomes") are still housing votes.
_PROJECT_WORDS = re.compile(
    r"\b(townhomes?|condo\w*|apartments?|units?|homes|final map|tentative map|tract"
    r"|development plan|shelter|manufactured homes?|mobile ?homes?)\b", re.I)
# A legal flag earns a line only when it is about state housing law or tenants:
# the year summary's state-mandate section. Permit prerequisites (CWA 404,
# endangered species, easements) are packet detail.
_LEGAL_CORE = re.compile(
    r"\b(housing element|density bonus|rhna|haa|housing accountability|builder'?s remedy"
    r"|sb ?\d+|ab ?\d+|gov(ernment)?\.? code|65915|65589|surplus land|inclusionary"
    r"|fair housing|affh|tenants?|evict\w*|rent (control|stabiliz\w*)|lcpa?|local coastal"
    r"|hcd|preempt\w*|ministerial)\b", re.I)
_POSITION_ACTIONS = {"voted no", "abstained", "spoke against", "spoke for"}
_LITIGATION = ("litigation", "closed session", " v. ", " vs. ")


def _clip(text, n):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _ledger_vote(v, meeting_date, dates_on_file):
    cast = v.get("meeting_date")
    if cast and cast != meeting_date and cast in dates_on_file:
        return None  # recounted; the record of the meeting that cast it has it
    if not (_filter_vote(v) or _HOUSING_CORE.search(str(v.get("item") or ""))
            or _PROJECT_WORDS.search(str(v.get("item") or ""))):
        return None
    line = f"VOTE: {_clip(v.get('item'), 300)} → {v.get('result', '?')}"
    if cast and cast != meeting_date:
        line += f" [cast {cast}]"
    if v.get("no"):
        # Contested: name both sides. A unanimous vote's split says it all.
        if v.get("yes"):
            line += f" (yes: {', '.join(v['yes'])})"
        line += f" (no: {', '.join(v['no'])})"
    if v.get("abstain"):
        line += f" (abstain: {', '.join(v['abstain'])})"
    return line + _unverified(v)


def _unverified(item):
    """Marker for a fact the watchdog could not confirm: the text search
    (`_unverified`) or the model reread that ties it to its item (`_reader`)."""
    reasons = [str(r) for r in item.get("_unverified") or []]
    if item.get("_reader"):
        reasons.append(f"reread says {item['_reader']}")
    return f" [unverified: {', '.join(reasons)}]" if reasons else ""


def _ledger_housing(h, record_has_ids):
    outcome = str(h.get("outcome") or "").strip()
    # Background a packet reprints (housing-element programs, site tables) is
    # "discussed" and tied to no agenda item; one 2026 meeting had 208 of them.
    # Some records (Planning Commission transcripts) carry no item ids at all;
    # there a discussed item stays if it names units or a filing number.
    if outcome.lower() == "discussed" and not h.get("item_id"):
        if record_has_ids or not (h.get("units") or h.get("filing_numbers")):
            return None
    line = f"HOUSING: [{h.get('type', '?')}] {_clip(h.get('description'), 400)}"
    if h.get("units"):
        line += f" ({h['units']} units)"
    if h.get("address"):
        line += f" @ {_clip(h['address'], 80)}"
    if outcome:
        line += f" → {outcome}"
    if h.get("state_law_flags"):
        line += f" [{', '.join(map(str, h['state_law_flags']))}]"
    return line + _unverified(h)


def _ledger_fiscal(f):
    amount = f.get("amount")
    if not _HOUSING_CORE.search(str(f.get("description") or "")):
        return None
    if isinstance(amount, (int, float)) and amount < LEDGER_FISCAL_MIN:
        return None
    line = f"FISCAL: {_clip(f.get('description'), 200)}"
    if isinstance(amount, (int, float)):
        line += f" (${amount:,.0f})"
    return line


def _ledger_legal(flag):
    text = str(flag)
    low = text.lower()
    if any(k in low for k in _LITIGATION) or not _LEGAL_CORE.search(text):
        return None
    return f"LEGAL: {_clip(text, 300)}"


def _ledger_position(p):
    if p.get("action") not in _POSITION_ACTIONS or not _is_relevant(str(p.get("on", ""))):
        return None
    return f"POSITION: {p.get('member', '?')} {p['action']}: {_clip(p.get('on'), 150)}"


def format_ledger(records):
    """Lean, deduplicated fact lines for a set of meeting records, in date order.

    Quotes and public comments are dropped: the year summary judges by votes, and
    they were a fifth of the old input. Movers and seconders are dropped too; a
    member's vote is in the VOTE line.
    """
    dates_on_file = {r.get("date") for r in records}
    parts = []
    for r in sorted(records, key=lambda r: (r.get("date", ""), r.get("body", ""))):
        if r.get("procedural_only"):
            continue
        d = r.get("date", "?")
        lines = []
        lines += [_ledger_vote(v, d, dates_on_file) for v in r.get("votes", [])]
        housing = r.get("housing_items", [])
        has_ids = any(h.get("item_id") for h in housing)
        lines += [_ledger_housing(h, has_ids) for h in housing]
        lines += [_ledger_fiscal(f) for f in r.get("fiscal_items", [])]
        lines += [_ledger_legal(x) for x in r.get("legal_flags", [])]
        lines += [_ledger_position(p) for p in r.get("council_positions", [])]
        lines = list(dict.fromkeys(x for x in lines if x))
        if lines:
            parts.append(f"### {d} {r.get('body', '')}\n" + "\n".join(lines))
    return "\n\n".join(parts)


def quarter_of(record):
    d = record.get("date", "")
    return f"{d[:4]}-Q{(int(d[5:7]) - 1) // 3 + 1}"


def ledger_chunks(records, max_chars=120000):
    """(label, ledger text) per quarter; a quarter over max_chars splits by meeting.

    A quarter keeps the cache stable: a new meeting re-runs its own quarter only.
    """
    by_q = defaultdict(list)
    for r in records:
        by_q[quarter_of(r)].append(r)
    out = []
    for q in sorted(by_q):
        recs = sorted(by_q[q], key=lambda r: r.get("date", ""))
        text = format_ledger(recs)
        if not text:
            continue
        if len(text) <= max_chars:
            out.append((q, text))
            continue
        part, size, n = [], 0, 1
        for block in text.split("\n\n"):
            if part and size + len(block) > max_chars:
                out.append((f"{q}-part{n}", "\n\n".join(part)))
                part, size, n = [], 0, n + 1
            part.append(block[:max_chars])
            size += len(block) + 2
        if part:
            out.append((f"{q}-part{n}" if n > 1 else q, "\n\n".join(part)))
    return out


def summarize_ledger_chunk(label, text):
    """Compile one quarter's ledger into a factual brief for the year summary."""
    _city = _city_name()
    _state = config.get("identity/state", "")
    prompt = f"""Below is a ledger of {_city}, {_state} government actions for {label}, one block per meeting, headed by the meeting date and body. Compile it into a factual brief that a later step will analyse.

Report, with dates, names and numbers exactly as given:
- Housing project actions: project, units, address, outcome, vote split, who voted no, state-law flags
- Zoning, density, parking, inclusionary and fee changes, and their direction
- Tenant protections, affordable housing finance, RHNA and state-mandate items
- Infrastructure and budget items relevant to development capacity
- Every recorded dissent or abstention on these items, by name

Facts only: no assessment, no advocacy framing, no recommendations. Skip anything procedural. Use short bullets grouped by topic. Under 500 words.

Only name people who appear by name in the ledger. Never invent or complete a name.

A line marked [unverified: ...] holds a fact the source document did not confirm (a unit count, voter names or a vote tally), or that a reread found belongs to another item. Keep it, and say "unverified" next to that fact.

{DATES_RULE}

Ledger:
{text}"""
    return call_claude(prompt, max_tokens=2000, system="", model=LEDGER_MODEL)


DATES_RULE = (
    "DATES: Report only actions taken in this period. Each record is headed by its "
    "meeting date; a VOTE marked [cast YYYY-MM-DD] was taken at that earlier meeting "
    "and is history. Staff reports and packets often recount earlier votes: never "
    "present a recounted vote as a new one."
)


def _ledger_cache_dir():
    return OUTPUT_DIR / "ledger-cache"


def _inputs_file(cache_file):
    return cache_file.with_suffix(".inputs")


def ledger_inputs_key(text):
    """Hash of the exact prompt input plus the prompt version.

    The old key was the digest's source hash, so a new quote or warrant re-ran the
    month. This key changes only when a line the model would read changes.
    """
    return f"ledger-v1 {hashlib.sha256(text.encode()).hexdigest()}\n"


def cache_is_fresh(cache_file, inputs):
    """A cached chunk summary is reusable only if built from this exact input.

    A cache with no .inputs file is treated as stale: nobody can vouch for it.
    """
    if not cache_file.exists() or cache_file.stat().st_size <= 100:
        return False
    recorded = _inputs_file(cache_file)
    return recorded.exists() and recorded.read_text() == inputs


def summarize_year_ledger(year, records, regenerated=None):
    """Summarize a year as cached quarterly briefs.

    Appends the label of every chunk it had to regenerate to `regenerated`.
    """
    if regenerated is None:
        regenerated = []
    _ledger_cache_dir().mkdir(parents=True, exist_ok=True)

    chunk_summaries = []
    for label, text in ledger_chunks(records):
        cache_file = _ledger_cache_dir() / f"{label}.md"
        inputs = ledger_inputs_key(text)
        if cache_is_fresh(cache_file, inputs):
            print(f"  Cached: {label}")
            chunk_summaries.append(f"## {label}\n{cache_file.read_text()}")
            continue
        print(f"  Summarizing {label} ({len(text):,} chars)...")
        result = summarize_ledger_chunk(label, text)
        if result is None:
            print(f"  WARNING: claude -p returned None for {label}, skipping.")
            continue
        cache_file.write_text(result)
        _inputs_file(cache_file).write_text(inputs)
        regenerated.append(label)
        chunk_summaries.append(f"## {label}\n{result}")
    return chunk_summaries


def _body_cache_dir():
    return OUTPUT_DIR / "body-cache"


def _body_summary_prompt(body, year, text, count, source="jsonl"):
    _city = _city_name()
    _state = config.get("identity/state", "")
    _advocate_role = config.get("advocacy/advocate_role", "housing advocate")
    return f"""You are analyzing local government meeting {'records' if source == 'jsonl' else 'summaries'} from {_city}, {_state} for a {_advocate_role}.

Body: {body}
Year: {year}
Number of {'substantive records' if source == 'jsonl' else 'meetings'}: {count}

Provide a concise executive summary of this body's activity for the year. Focus on:
- Housing project votes: approvals and denials, with unit counts, vote splits, and who dissented
- Zoning and density actions: any changes to density caps, parking requirements, single-family zoning, or land use designations
- Affordable housing: bond financing, inclusionary policy changes, CDBG/HOME allocations
- Tenant protections: rent stabilization, relocation assistance, just-cause eviction measures
- State housing mandate responses: RHNA compliance, SB 9/SB 10 implementation, "local control" resolutions
- Budget and infrastructure decisions relevant to development capacity
- Controversies or significant public opposition on housing/development items
- Individual council member votes on contested items — name who voted which way

Analytical framework for housing assessment:
- Approving housing projects (market-rate or affordable) = pro-housing. Blocking them = anti-housing.
- Removing or raising density caps = pro-housing. Adding or maintaining caps = anti-housing.
- Tenant protections (relocation assistance, just-cause eviction, rent stabilization) are genuinely pro-housing.
- Using high inclusionary rates to block a SPECIFIC compliant project is anti-housing (poison pill). Raising citywide inclusionary rates as policy is pro-housing.
- Judge by VOTES, not rhetoric. Note when stated positions contradict voting records.

Be specific — name projects, vote counts, dollar amounts, who dissented. Skip procedural items.
Keep it to 400-600 words.

CRITICAL: Only name individuals who appear BY NAME in the source data below. NEVER invent, guess, or fill in names. Hallucinating names is worse than leaving a gap.

{DATES_RULE}

Meeting data:
{text}"""


def summarize_body_year(body, year, summaries, source="prose"):
    """Summarize a body's year of activity, chunking large record sets."""
    if source in ("jsonl", "monthly"):
        text = format_records_for_prompt(summaries, scored_data=SCORED_DATA)
        count = len([r for r in summaries if not r.get("procedural_only")])
    else:
        combined = []
        for s in summaries:
            combined.append(f"### {s['date']}\n{s['content']}\n")
        text = "\n".join(combined)
        count = len(summaries)

    if len(text) <= 100000:
        prompt = _body_summary_prompt(body, year, text, count, source)
        return call_claude(prompt, max_tokens=2000)

    if source not in ("jsonl", "monthly"):
        text = text[:150000] + "\n[...truncated...]"
        prompt = _body_summary_prompt(body, year, text, count, source)
        return call_claude(prompt, max_tokens=2000)

    _body_cache_dir().mkdir(parents=True, exist_ok=True)
    chunks = chunk_records(summaries)
    body_slug = body.lower().replace(" ", "-").replace("/", "-")[:60]
    print(f"    Chunking {body} into {len(chunks)} pieces ({len(text):,} chars total)")

    chunk_summaries = []
    for i, chunk in enumerate(chunks):
        dates = sorted(set(r.get("date", "?") for r in chunk))
        label = f"{dates[0]}_{dates[-1]}" if len(dates) > 1 else dates[0]
        cache_file = _body_cache_dir() / f"{year}-{body_slug}-chunk{i}-{label}.md"

        if cache_file.exists() and cache_file.stat().st_size > 100:
            print(f"    Cached: chunk {i+1}/{len(chunks)}")
            chunk_summaries.append(cache_file.read_text())
            continue

        chunk_text = format_records_for_prompt(chunk, scored_data=SCORED_DATA)
        chunk_count = len([r for r in chunk if not r.get("procedural_only")])
        print(f"    Summarizing chunk {i+1}/{len(chunks)} ({chunk_count} records, {len(chunk_text):,} chars)...")
        prompt = _body_summary_prompt(body, year, chunk_text, chunk_count, source)
        result = call_claude(prompt, max_tokens=2000)
        if result is None:
            print(f"    WARNING: chunk {i+1} returned None, skipping.")
            continue
        cache_file.write_text(result)
        chunk_summaries.append(result)

    if not chunk_summaries:
        return None
    if len(chunk_summaries) == 1:
        return chunk_summaries[0]

    combined_chunks = "\n\n".join(
        f"### Part {i+1}\n{s}" for i, s in enumerate(chunk_summaries)
    )
    _city = _city_name()
    _state = config.get("identity/state", "")
    _advocate_role = config.get("advocacy/advocate_role", "housing advocate")
    merge_prompt = f"""You are synthesizing chunked summaries of {body} activity in {_city}, {_state} for {year}, for a {_advocate_role}.

Below are {len(chunk_summaries)} partial summaries covering different periods of the year. Merge into one cohesive summary of this body's full year.

Preserve all specific details: project names, unit counts, vote splits, individual votes, dollar amounts. Do not generalize away specifics.
Keep it to 400-600 words.

CRITICAL: Only name individuals who appear BY NAME below. NEVER invent names.

Partial summaries:
{combined_chunks}"""
    return call_claude(merge_prompt, max_tokens=2000, system="")


def combine_year_summary(year, body_summaries):
    combined = "\n\n".join(
        f"## {body}\n{summary}" for body, summary in body_summaries.items()
    )

    etrakit_section = ""
    if year in ETRAKIT_DATA and ETRAKIT_DATA[year]["filings"]["total"] > 0:
        prev = ETRAKIT_DATA.get(year - 1)
        etrakit_section = "\n\n" + format_etrakit_for_prompt(ETRAKIT_DATA[year], prev_stats=prev)
    downtown_section = format_downtown_apr_for_prompt(APR_DATA, year)
    if downtown_section:
        etrakit_section += "\n\n" + downtown_section

    _city = _city_name()
    _state = config.get("identity/state", "")
    _advocate_role = config.get("advocacy/advocate_role", "housing advocate")
    prompt = f"""You are writing an executive summary of {_city}, {_state} city governance for {year}, for a {_advocate_role}.

Below are summaries of government activity for the year, followed by development pipeline data (discretionary project filings and building permit activity from etrakit). Synthesize into a single cohesive executive summary.

PRIORITY ORDER — structural decisions before project-level decisions. A density cap shapes every project that follows; an individual project approval is just one outcome within that structure. Lead with what changed the rules, then show what happened under those rules.

1. Opens with 2-3 sentences capturing the year's character for housing production and tenant protection
2. **Zoning and density**: Any changes to density caps, parking minimums, land use redesignations, inclusionary rates, discretionary review authority, fee structures. Note direction (more restrictive or less). These are the HIGHEST IMPACT decisions — they shape the entire regulatory environment for years. Connect policy changes to filing trends where the data supports it.
3. **Development pipeline**: Analyze discretionary filing trends (are developers filing more or fewer projects?), building permit issuance, and construction completions. Filings are a LEADING INDICATOR of council policy — when council imposes restrictions, filings drop. When they streamline, filings rise. A drop in filings after a policy change IS the finding. This section connects cause (structural decisions above) to effect (market response).
4. **Tenant protections**: Rent stabilization, relocation assistance, just-cause eviction — what passed, what failed, who voted which way.
5. **State mandate compliance**: RHNA progress, responses to state housing laws (SB 79, HAA, density bonus), any "local control" resolutions or coalition opposition.
6. **Housing supply table**: List every housing project voted on, with unit counts, vote splits, who dissented, and outcome. Note which projects were shielded by state law (HAA, SB 330 vesting, density bonus) vs. genuinely discretionary approvals. Individual project votes matter, but they are outcomes within the structural framework above — not the story itself.
7. **Affordable housing finance**: Bonds, CDBG/HOME allocations, inclusionary policy.
8. **Infrastructure and budget** relevant to development capacity.
9. **Council member vote patterns**: Who voted for structural changes (density caps, zoning, tenant protections)? Those votes reveal more than project votes, since most project votes are legally compelled. Focus on contested structural votes where members had real discretion.

Analytical framework:
- ACTIONS OVER WORDS. Assess the council's year by what it approved and blocked, not what members said.
- Tenant protections are genuinely pro-housing policy.
- Using high inclusionary rates to kill a specific compliant project is anti-housing, even though inclusionary policy itself is pro-housing.
- Note supply skepticism: members who claim to support housing but vote against projects.
- Development filings measure market confidence in the regulatory environment. Declining filings after restrictive policy = the market responding to council's signal.
- Distinguish state-law-compelled approvals (HAA, density bonus, SB 35) from genuine discretionary approvals. Compliance is not leadership.
- Structural changes (upzoning, cap removal, parking elimination) create future capacity. Structural restrictions (density caps, expanded discretionary review) destroy it.
- Declining development filings after restrictive policy changes are CONFIRMING EVIDENCE of anti-housing impact.

Do NOT assign letter grades or numerical scores to the city or to individual council members. Present the factual record — votes, trends, contradictions — and let it speak for itself.

Be specific. Name projects, dollar amounts, vote outcomes, individual votes on contested items.

CRITICAL: Only name individuals who appear BY NAME in the body summaries below. NEVER invent, guess, or fill in names. If individual votes are not documented, say so. Hallucinating names is worse than leaving a gap.

DATES: Report only actions taken in {year}, placed in the month the summaries give for them. An action the summaries describe as earlier history is context, never a {year} vote.

Target length: 1200-1800 words.

Body summaries:
{combined}{etrakit_section}"""

    return call_claude(prompt, max_tokens=5000, system="", timeout=900)


def create_overall_summary(year_summaries):
    combined = "\n\n---\n\n".join(
        f"# {year}\n{summary}" for year, summary in sorted(year_summaries.items())
    )

    _city = _city_name()
    _state = config.get("identity/state", "")
    _advocate_role = config.get("advocacy/advocate_role", "housing advocate")
    years_covered = sorted(year_summaries.keys())
    prompt = f"""You are writing a comprehensive executive summary covering {_city}, {_state} city governance from {years_covered[0]} through {years_covered[-1]}. This is for a {_advocate_role}.

Below are executive summaries for each year. Synthesize into a single narrative:

1. **The arc of housing production**: How many units were approved vs blocked? What was the net direction — more housing or less? Which projects were the biggest wins and losses?
2. **Council member vote patterns across years**: Who consistently approved housing? Who consistently blocked it? Who used pro-housing rhetoric while voting anti-housing (supply skepticism)? Track individual patterns across years — are members getting better or worse?
3. **Density and zoning trajectory**: Did density caps go up or down? Did parking requirements change? Did the city respond to state mandates or resist them?
4. **Tenant protection trajectory**: What passed, what failed, and who was on which side?
5. **The inclusionary question**: Was inclusionary policy used to genuinely increase affordable production, or weaponized to block specific projects?
6. **Turning points**: Which votes or policy changes most significantly shaped the housing landscape?
7. **Current trajectory**: Is the council moving toward more housing production or less? What does the advocate need to watch?

Analytical framework:
- ACTIONS OVER WORDS. A member's speeches and resolutions are noise. Their votes on projects, density, and zoning are signal.
- Tenant protections (relocation assistance, just-cause eviction, rent stabilization) are genuinely pro-housing.
- Using inclusionary rates to kill specific compliant projects is anti-housing. Raising citywide inclusionary rates is pro-housing.
- Supply skepticism — claiming to support housing while blocking projects — is the most common and most damaging form of anti-housing politics. Name it when the vote record shows it.
- Both market-rate and affordable housing add supply. Blocking either is anti-housing.

Be specific — name projects, policies, vote patterns, dollar amounts. Be analytical, not descriptive. This is an advocacy tool.

CRITICAL: Only name individuals who appear BY NAME in the year summaries below. NEVER invent, guess, or fill in names of council members, commissioners, or other officials. If you are uncertain whether someone served in a given year, do not name them. Hallucinating names is worse than leaving a gap.

Target length: 1500-2500 words.

Year-by-year summaries:
{combined}"""

    return call_claude(prompt, max_tokens=6000, system="")


def year_summary_done(year):
    """Check if a year summary already has real content (not just a stub)."""
    label = f"{year}" if year != 2021 else "2020-2021"
    outfile = OUTPUT_DIR / f"executive-summary-{label}.md"
    return outfile.exists() and outfile.stat().st_size > 200


def overall_is_stale(overall_file):
    """True when a year summary was written after the overall one. A year rewritten by
    hand or by a --year run never reached the overall summary: on 2026-12-02 the 2026
    summary was rebuilt at 11:56 from the new ledger, after the overall one at 07:02."""
    built = overall_file.stat().st_mtime
    return any(p.stat().st_mtime > built for p in OUTPUT_DIR.glob("executive-summary-*.md")
               if p != overall_file)


def main():
    global MODE, client, CITY_OVERRIDE, OUTPUT_DIR

    parser = argparse.ArgumentParser(description="Generate executive summaries")
    parser.add_argument("--mode", choices=["api", "local"], default="local",
                        help="api=Claude API ($), local=claude -p (subscription, $0)")
    parser.add_argument("--source", choices=["ledger", "jsonl"], default="ledger",
                        help="ledger=lean quarterly ledger of the city's meetings (default), "
                             "jsonl=individual records per body (more tokens)")
    parser.add_argument("--year", type=int,
                        help="Generate summary for a single year only")
    parser.add_argument("--agency", type=str,
                        help="Filter to a specific agency (substring match, e.g. 'Carlsbad')")
    parser.add_argument("--force", action="store_true",
                        help="Regenerate even if cached/completed")
    args = parser.parse_args()

    MODE = args.mode
    source = args.source

    if MODE == "api":
        import anthropic
        client = anthropic.Anthropic()

    global SCORED_DATA, ETRAKIT_DATA, APR_DATA
    SCORED_DATA = load_scored_records()

    agency_filter = args.agency
    # Permit data dirs are slugged with underscores (e.g. "solana_beach"), so a
    # multi-word --agency has to be slugged the same way or the lookup silently
    # finds nothing. Agencies on non-etrakit platforms return zeros, which the
    # prompt builder already skips.
    etrakit_city = (agency_filter.lower().replace(" ", "_").replace("-", "_")
                    if agency_filter else config.get("identity/primary_city_slug", "oceanside"))
    apr_city = etrakit_city

    for yr in range(2020, 2027):
        ETRAKIT_DATA[yr] = load_etrakit_stats(yr, city=etrakit_city)
    APR_DATA = load_downtown_apr_stats(city=apr_city)
    etrakit_years = [yr for yr in ETRAKIT_DATA if ETRAKIT_DATA[yr].get("filings", {}).get("total", 0) > 0]
    apr_years = sorted(APR_DATA.keys()) if APR_DATA else []
    print(f"Mode: {MODE} | Source: {source} | Force: {args.force} | Scored: {len(SCORED_DATA)} records | Etrakit: {sorted(etrakit_years)} | APR downtown: {apr_years}")

    if agency_filter:
        # Keep a name given in mixed case ("City of San Diego"); .title() would
        # print "City Of San Diego" in every heading and prompt.
        CITY_OVERRIDE = agency_filter if agency_filter != agency_filter.lower() else agency_filter.title()
        agency_slug = agency_filter.lower().replace(" ", "-")
        OUTPUT_DIR = REPO_ROOT / "output" / "executive-summaries" / agency_slug
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    if source == "ledger":
        by_year_raw = load_city_meetings_by_year(agency_filter or _city_name())
    elif source == "jsonl":
        by_year_raw = load_jsonl_by_year(agency_filter=agency_filter)
    else:
        by_year_raw = load_summaries_by_year()

    year_summaries = {}
    updated_years = []  # ledger path: years whose summary was rewritten this run

    years_to_process = sorted(by_year_raw.keys())

    if args.year:
        if args.year not in by_year_raw:
            print(f"No data for year {args.year}. Available: {sorted(by_year_raw.keys())}")
            return
        years_to_process = [args.year]

    if source == "ledger":
        # Ledger path: one city's meetings by quarter; merge 2020 into 2021
        if 2020 in by_year_raw and 2021 in by_year_raw:
            by_year_raw[2021] = by_year_raw[2020] + by_year_raw[2021]
            years_to_process = [y for y in years_to_process if y != 2020]

        for year in years_to_process:
            records = by_year_raw[year]
            label = f"{year}" if year != 2021 else "2020-2021"

            print(f"\n{'='*60}")
            print(f"Processing {label} ({len(records)} meetings)")
            print(f"{'='*60}")

            regenerated = []
            chunk_summaries = summarize_year_ledger(year, records, regenerated)
            if not args.force and not regenerated and year_summary_done(year):
                outfile = OUTPUT_DIR / f"executive-summary-{label}.md"
                content = outfile.read_text()
                header_end = content.find("\n\n")
                year_summaries[year] = content[header_end+2:] if header_end > 0 else content
                print(f"  Skipping {label}: every chunk unchanged ({outfile.stat().st_size:,} bytes)")
                continue
            updated_years.append(year)
            if not chunk_summaries:
                print(f"  WARNING: No chunk summaries produced for {label}.")
                continue

            combined = "\n\n".join(chunk_summaries)
            print(f"  Combining {len(chunk_summaries)} quarterly briefs into year summary...")
            year_exec = combine_year_summary(year, {"quarterly briefs": combined})
            year_summaries[year] = year_exec

            outfile = OUTPUT_DIR / f"executive-summary-{label}.md"
            outfile.write_text(f"# {_city_name()}, {config.get('identity/state', '')} — Executive Summary {label}\n\n{year_exec}\n")
            print(f"  Saved: {outfile} ({outfile.stat().st_size:,} bytes)")

    else:
        # JSONL/prose path: per-body (original logic)
        by_year = by_year_raw
        if not agency_filter and 2020 in by_year and 2021 in by_year:
            for body, summaries in by_year[2020].items():
                by_year[2021][body] = summaries + by_year[2021].get(body, [])
            years_to_process = [y for y in years_to_process if y != 2020]

        for year in years_to_process:
            label = f"{year}" if (year != 2021 or agency_filter) else "2020-2021"
            if not args.force and year_summary_done(year):
                outfile = OUTPUT_DIR / f"executive-summary-{label}.md"
                content = outfile.read_text()
                header_end = content.find("\n\n")
                year_summaries[year] = content[header_end+2:] if header_end > 0 else content
                print(f"\n{'='*60}")
                print(f"Skipping {label} (already done)")
                print(f"{'='*60}")
                continue

            bodies = by_year[year]
            total = sum(len(s) for s in bodies.values())
            print(f"\n{'='*60}")
            print(f"Processing {year} ({total} records across {len(bodies)} bodies)")
            print(f"{'='*60}")

            body_summaries = {}
            for body in sorted(bodies.keys()):
                summaries = bodies[body]
                print(f"  Summarizing {body} ({len(summaries)} records)...")
                result = summarize_body_year(body, year, summaries, source=source)
                if result is None:
                    print(f"  WARNING: claude -p returned None for {body} {year}, skipping.")
                    continue
                body_summaries[body] = result

            print(f"  Combining into year executive summary...")
            year_exec = combine_year_summary(year, body_summaries)
            year_summaries[year] = year_exec

            outfile = OUTPUT_DIR / f"executive-summary-{label}.md"
            outfile.write_text(f"# {_city_name()}, {config.get('identity/state', '')} — Executive Summary {label}\n\n{year_exec}\n")
            print(f"  Saved: {outfile}")

    # Overall summary (skip for single-year runs)
    if args.year:
        print("\nDone (single-year mode, skipping overall synthesis).")
        return

    overall_file = OUTPUT_DIR / "executive-summary-full.md"
    if not args.force and overall_file.exists() and overall_file.stat().st_size > 500:
        all_years_done = all(year_summary_done(y) for y in years_to_process)
        if all_years_done and not updated_years and not overall_is_stale(overall_file):
            print(f"\nOverall summary exists ({overall_file.stat().st_size:,} bytes), skipping.")
            print("Use --force to regenerate.")
            print("\nDone.")
            return

    print(f"\n{'='*60}")
    print("Creating overall executive summary...")
    print(f"{'='*60}")
    overall = create_overall_summary(year_summaries)
    overall_file.write_text(
        f"# {_city_name()}, {config.get('identity/state', '')} — Comprehensive Executive Summary\n\n{overall}\n"
    )
    print(f"Saved: {overall_file} ({overall_file.stat().st_size:,} bytes)")
    print("\nDone.")


if __name__ == "__main__":
    main()
