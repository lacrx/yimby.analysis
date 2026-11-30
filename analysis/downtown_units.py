#!/usr/bin/env python3
"""Filed housing units inside the D-Downtown District, the area the density cap governs.

"Downtown" means Oceanside's Article 12 D-Downtown District: parcels whose
zoning code begins "D-". That is the entity the city itself legislates against,
and it is the area the 86 du/acre mixed-use cap applies to. Never infer downtown
from street names, addresses, or ZIP codes.

Cap timeline, from watchdog meeting records (Oceanside agency only):
  2019-08-21  Reso 19-R0562-1 removed the 43 du/ac cap and FAR limits for the
              residential component of downtown mixed-use, enabling 168 du/ac.
  2022-07-11  ZA22-00002 / LCPA22-00002 proposed reinstating a cap at 75 du/ac.
  2023-10-04  Staff recommended 100 du/ac with bonus to 200; an 85 du/ac
              alternate motion tied 2-2.
  2023-10-18  Adopted 86 du/ac with no density bonus enhancement, 3-2.
  2023-11-01  Ordinance adopted, amending Article 12 and the LCP Implementation
              Plan.
  2023-12-01  Effective OUTSIDE the Coastal Zone, with coastal portions pending
              Coastal Commission certification.
  2026-02     CCC certified the 86 du/acre cap (LCP-6-OCN-25-0029-2), with
              suggested modifications including a Coastal Act savings clause
              that lets the City deny density bonus waivers on coastal resource
              grounds. CCC also converted the older 5,500-unit downtown maximum
              to a non-binding "target" as an SB 330 violation.
  2026-06-03  Council adopted the CCC-modified text (Ordinance 21-ORO740-1, 4-1).

The legal effective date is NOT when the effect starts. Through 2024 and 2025
staff stated no cap applied downtown, and projects were approved at 122 to 184
du/acre under SB 330 vesting. That does not mean the cap had no effect: a
developer underwriting a downtown project prices in announced legislation long
before certification, because the risk it lands mid-entitlement is itself
disqualifying. The cap killed the downtown market-rate pipeline from the
October 2023 vote onward.

Method: HCD APR Table A is the source, because it carries real unit counts
rather than parsed prose and covers ministerial approvals. Rows are grouped by
APP_SUBMIT_DT year (filed, not approved), units from TOT_PROPOSED_UNITS.

Placement, first that works: the APN's parcel centroid in stoside.data's
parcels file, then the zone the city GIS returned for that APN (watchdog's
reference/apn-zones.json, "D-" prefix), then the row's own LATITUDE/LONGITUDE,
point-in-polygon against the D-District boundary. Zone beats coordinates
because vague addresses ("MISSION AVE" for Blocks 5 & 20, zone D-1) geocode
to a street 1.8 km away. Until 2026-11-30 only the centroid was used, and
563 rows (4,348 units) whose APN is not in the parcels file were dropped,
which is why this ran under the KB's 2023 figure (1,092 vs 1,465).

Two kinds of repeat are handled. A filing HCD lists in two APR years (same
APN, tracking ID, unit category and submit date) counts once. A project
refiled under a new number in a later year (712 Seagaze Dr: 2021, 2022,
2023) counts in "filed" every time, which is what Table A records, and only
in its first year in "new", keyed by APN and street address.

This script counts units; it does not by itself establish policy impact. For
that, use the three-check method in the KB article
land-use-analysis/policy-impact-filing-analysis: prior years same geography,
same year different geography (the control that rules out a market-wide
explanation), and same year same geography. Check 3 requires separating
genuinely new applications from refiled or revised pre-cap projects riding
SB 330 vesting, which a raw APP_SUBMIT_DT count will not do. Downtown filings
in 2024 were almost entirely the latter.

Do NOT use the etrakit `is_downtown` field for a time series. Most 2020-24
permits were scraped without an APN, so the field is null (unknown) for them
since yimby.watchdog#21; only 2025 on is mostly placed. APN 1571008400
(North River Farms) carries 406 new-house permits by itself.

Usage:
    python downtown_units.py                 # table with join coverage
    python downtown_units.py --since 2022    # limit start year
    python downtown_units.py --json
    python downtown_units.py --cap-timeline  # print the ordinance history
"""

import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "lib"))
sys.path.insert(0, str(REPO_ROOT))

from civic_utils import _load_downtown_boundary, _load_apn_centroids, watchdog_data_dir
import config

# Placement coverage below this fraction means the year's downtown figure cannot
# carry an argument on its own.
COVERAGE_WARN = 0.90

CAP_TIMELINE = __doc__.split("Cap timeline")[1].split("Method:")[0].rstrip()


def submit_year(value):
    """Year from an APR APP_SUBMIT_DT, which appears as M/D/YYYY or YYYY-..."""
    if not value or len(value) < 4:
        return None
    try:
        return int(value.split("/")[-1]) if "/" in value else int(value[:4])
    except ValueError:
        return None


def load_apn_zones():
    """APN -> zone codes the city GIS returned, from the watchdog's enrich cache."""
    path = watchdog_data_dir() / "reference" / "apn-zones.json"
    if not path.exists():
        return {}
    cache = json.loads(path.read_text())
    return {apn: e["zones"] for apn, e in cache.items() if e.get("zones") and not e.get("error")}


def place(row, centroids, zones, boundary):
    """(is_downtown, method) for one APR row, or (None, None) if nothing places it."""
    from shapely.geometry import Point

    apn = (row.get("APN", "") or "").replace("-", "")
    if apn in centroids:
        lon, lat = centroids[apn]
        return boundary.contains(Point(lon, lat)), "centroid"
    if apn in zones:
        return any(z.startswith("D-") for z in zones[apn]), "zone"
    try:
        lat, lon = float(row.get("LATITUDE") or 0), float(row.get("LONGITUDE") or 0)
    except ValueError:
        lat = lon = 0
    if lat and lon:
        return boundary.contains(Point(lon, lat)), "latlon"
    return None, None


def tally(city="oceanside", since=2018):
    """Downtown vs rest filed units per year, with placement coverage.

    "downtown" and "rest" count every distinct filing; "downtown_new" counts a
    project only in the first year its parcel and address appear.
    """
    boundary = _load_downtown_boundary()
    if not boundary:
        raise SystemExit("No D-District boundary available (expected d-district-zoning.geojson)")
    centroids = _load_apn_centroids()
    if not centroids:
        raise SystemExit("No parcel centroids available for the APN join")
    zones = load_apn_zones()
    apr = watchdog_data_dir() / "hcd-apr-tablea.csv"
    if not apr.exists():
        raise SystemExit(f"APR Table A not found: {apr}")

    rows = []
    with open(apr) as fh:
        for row in csv.DictReader(fh):
            if city.lower() not in (row.get("JURIS_NAME", "") or "").lower():
                continue
            year = submit_year(row.get("APP_SUBMIT_DT", ""))
            if year is not None:
                rows.append((year, row))
    rows.sort(key=lambda yr: (yr[0], yr[1].get("APP_SUBMIT_DT", "")))

    years = defaultdict(lambda: {
        "downtown": 0, "rest": 0, "downtown_new": 0, "rows": 0, "placed": 0,
        "by": defaultdict(int), "units_dropped": 0, "repeats_skipped": 0,
    })
    seen_filing = set()
    first_year = {}
    for year, row in rows:
        apn = (row.get("APN", "") or "").replace("-", "")
        filing = (apn, row.get("JURS_TRACKING_ID", ""), row.get("UNIT_CAT", ""),
                  row.get("APP_SUBMIT_DT", ""))
        project = (apn, " ".join((row.get("STREET_ADDRESS", "") or "").upper().split()))
        first_year.setdefault(project, year)
        if year < since:
            seen_filing.add(filing)
            continue
        bucket = years[year]
        if filing in seen_filing:
            bucket["repeats_skipped"] += 1
            continue
        seen_filing.add(filing)
        try:
            units = int(float(row.get("TOT_PROPOSED_UNITS", 0) or 0))
        except (ValueError, TypeError):
            units = 1
        units = max(units, 1)

        bucket["rows"] += 1
        downtown, method = place(row, centroids, zones, boundary)
        if method is None:
            bucket["units_dropped"] += units
            continue
        bucket["placed"] += 1
        bucket["by"][method] += 1
        if downtown:
            bucket["downtown"] += units
            if first_year[project] == year:
                bucket["downtown_new"] += units
        else:
            bucket["rest"] += units

    for bucket in years.values():
        bucket["by"] = dict(bucket["by"])
        bucket["total"] = bucket["downtown"] + bucket["rest"]
        bucket["coverage"] = bucket["placed"] / bucket["rows"] if bucket["rows"] else 0.0
        bucket["downtown_pct"] = (
            round(bucket["downtown"] / bucket["total"] * 100) if bucket["total"] else 0
        )
    return years


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--city", default=config.get("identity/primary_city_slug", "oceanside"))
    ap.add_argument("--since", type=int, default=2018, help="first submit year to report")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--cap-timeline", action="store_true",
                    help="print the density cap ordinance history and exit")
    args = ap.parse_args()

    if args.cap_timeline:
        print("Downtown density cap timeline" + CAP_TIMELINE)
        return

    if args.city.lower() != "oceanside":
        raise SystemExit(f"Only Oceanside has a D-District boundary and parcel centroids; got '{args.city}'")

    years = tally(city=args.city, since=args.since)
    if args.json:
        print(json.dumps({
            "city": args.city,
            "metric": "filed housing units inside the Article 12 D-Downtown District",
            "source": "HCD APR Table A, APP_SUBMIT_DT year, TOT_PROPOSED_UNITS",
            "placement": "parcel centroid, else GIS zone for the APN, else the row's lat/lon; D-District boundary",
            "years": {str(y): b for y, b in sorted(years.items())},
        }, indent=2))
        return

    print("=== FILED HOUSING UNITS, D-DOWNTOWN DISTRICT vs REST OF CITY ===")
    print("    source: HCD APR Table A, by APP_SUBMIT_DT (filed, not approved)")
    print("    placement: parcel centroid, else GIS zone, else the row's lat/lon\n")
    print(f"  {'year':<6}{'downtown':>10}{'dt new':>8}{'rest':>8}{'dt share':>10}{'placed':>8}{'units unplaced':>16}")
    for y, b in sorted(years.items()):
        flag = "  <-- low coverage" if b["coverage"] < COVERAGE_WARN else ""
        print(f"  {y:<6}{b['downtown']:>10}{b['downtown_new']:>8}{b['rest']:>8}{b['downtown_pct']:>9}%"
              f"{round(b['coverage'] * 100):>7}%{b['units_dropped']:>16}{flag}")

    weak = [str(y) for y, b in sorted(years.items()) if b["coverage"] < COVERAGE_WARN]
    print(f"\n  'dt new' counts a downtown project only in the first year its parcel and"
          f"\n  address appear; refilings under a new number count in 'downtown' only."
          f"\n  Units unplaced have no parcel, zone or coordinates and count nowhere.")
    if weak:
        print(f"  Treat these years as soft, coverage under {round(COVERAGE_WARN * 100)}%: {', '.join(weak)}")
    print("\n  The current year is absent until the APR is filed in April of the"
          "\n  following year. Do not substitute etrakit is_downtown for it; see the"
          "\n  module docstring for why that field is unusable as a series.")


if __name__ == "__main__":
    main()
