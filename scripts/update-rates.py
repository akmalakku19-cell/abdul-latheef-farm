#!/usr/bin/env python3
"""Check Kasaragod/Kerala mandi pages for newer Agmarknet rates.

Runs 4x daily via GitHub Actions (07:30/12:30/16:30/20:30 IST),
because mandi reports are published at varying times of day and
markets do not report every day. A crop is updated when a report with
a NEWER date than the stored one is found, or a same-date report from
a higher-priority (nearer Kasaragod) market. checkedAt is refreshed
on every run so the app/repo shows the check actually happened, even
when no market has reported anything newer. On any fetch/parse
failure the previous rate is kept. Never invents a price.
"""
import html
import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RATES_FILE = ROOT / "rates.json"
UA = {"User-Agent": "Mozilla/5.0 (compatible; AbdulLatheefFarmRates/1.0)"}

# (market label, url, only-crops) in priority order: Kasaragod first.
# kasargod-market returned 404 on farmer.in (22-24 Dec 2026); kept in
# list so it is picked up automatically if the page appears.
# Pepper/cocoa are often not reported in Kasaragod for days, so nearby
# Kerala fallback markets are included for those crops only (labelled
# with their own market name/date in the app). Verified 24 Dec 2026:
# Kannur pepper 23 Dec, Pulpally cocoa 23 Dec.
MARKETS = [
    ("Neeleswaram, Kasaragod", "https://farmer.in/mandi/kerala/neeleswaram-market/", None),
    ("Manjeswaram, Kasaragod", "https://farmer.in/mandi/kerala/manjeswaram-market/", None),
    ("Kanjangadu, Kasaragod", "https://farmer.in/mandi/kerala/kanjangadu-market/", None),
    ("Kasargod, Kasaragod", "https://farmer.in/mandi/kerala/kasargod-market/", None),
    ("Kannur, Kerala", "https://farmer.in/mandi/kerala/kannur-market/", {"pepper"}),
    ("Pulpally, Kerala", "https://farmer.in/mandi/kerala/pulpally-market/", {"cocoa"}),
    ("Thodupuzha, Kerala", "https://farmer.in/mandi/kerala/thodupuzha-market/", {"cocoa"}),
    ("Kottayam, Kerala", "https://farmer.in/mandi/kerala/kottayam-market/", {"cocoa"}),
]
PRIORITY = {market: i for i, (market, _url, _only) in enumerate(MARKETS)}

# crop key -> (display name, commodity name patterns in the table, sane ₹/quintal range)
CROPS = {
    "pepper": ("Black Pepper", [r"Black pepper", r"Pepper garbled"], (10000, 250000)),
    "coconut": ("Coconut", [r"Coconut(?!\s*(?:Oil|Seed))"], (500, 30000)),
    "cocoa": ("Cocoa", [r"Cocoa"], (2000, 100000)),
}

DATE_RE = re.compile(r"wholesale rates for (\d{1,2} [A-Za-z]+ \d{4})", re.I)


def fetch_text(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw = resp.read().decode("utf-8", "ignore")
    raw = re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw, flags=re.S | re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    return re.sub(r"\s+", " ", text)


def parse_market(market, url, only=None):
    """Return {crop_key: candidate dict} from one market page."""
    text = fetch_text(url)
    m = DATE_RE.search(text)
    if not m:
        print(f"  {market}: no report date found, skipping")
        return {}
    try:
        date = datetime.strptime(m.group(1), "%d %B %Y").date().isoformat()
    except ValueError:
        print(f"  {market}: unparseable date {m.group(1)!r}, skipping")
        return {}
    found = {}
    for key, (name, patterns, (lo, hi)) in CROPS.items():
        if only and key not in only:
            continue
        for pat in patterns:
            # Table row shape: "<Commodity> ₹<min> ₹<max> ₹<modal>"
            row = re.search(
                pat + r"\s+₹\s*([\d,]+)\s+₹\s*([\d,]+)\s+₹\s*([\d,]+)", text, re.I
            )
            if not row:
                continue
            modal = int(row.group(3).replace(",", ""))
            if not (lo <= modal <= hi):
                print(f"  {market}: {name} modal {modal} outside sane range, ignoring")
                continue
            found[key] = {
                "key": key, "name": name, "price": modal, "unit": "quintal",
                "market": market, "date": date,
                "source": "Agmarknet via farmer.in",
                "note": f"₹{round(modal/100)}/kg" if key in ("coconut", "cocoa") else "",
            }
            break
    print(f"  {market}: report {date}, crops {sorted(found) or 'none of ours'}")
    return found


ECOSTAT_URL = "https://ecostat.kerala.gov.in/data-subset/533"

def parse_ecostat():
    """Kasaragod Arecanut Dry New / Dry Old (district average, Rs/quintal)
    from Kerala Ecostat. Verified 29 Dec 2026: 28/12/2026 New 29,500,
    Old 41,000. Returns {} on any failure; never invents a price."""
    text = fetch_text(ECOSTAT_URL)
    found = {}
    for key, name, label in [
        ("arecanutNew", "Arecanut New", "Arecanut Dry New"),
        ("arecanutOld", "Arecanut Old", "Arecanut Dry Old"),
    ]:
        m = re.search(r"(\d{2})/(\d{2})/(\d{4})\s+Kasaragod\s+" + re.escape(label) +
                      r"\s*\(Quintal\)\s+([\d,]+)", text)
        if not m:
            print(f"  Ecostat: {label} Kasaragod row not found, keeping previous")
            continue
        price = int(m.group(4).replace(",", ""))
        if not (5000 <= price <= 200000):
            print(f"  Ecostat: {label} {price} outside sane range, ignoring")
            continue
        found[key] = {
            "key": key, "name": name, "price": price, "unit": "quintal",
            "market": "Kasaragod (district average)",
            "date": f"{m.group(3)}-{m.group(2)}-{m.group(1)}",
            "source": f"Kerala Ecostat — {label}",
            "note": "Adka puthiyathu (dry new)" if key == "arecanutNew" else "Adka pazhayathu (dry old)",
        }
    if found:
        print(f"  Ecostat: {sorted(found)} {found[next(iter(found))]['date']}")
    return found


def main():
    data = json.loads(RATES_FILE.read_text(encoding="utf-8"))
    existing = {c["key"]: c for c in data.get("crops", [])}

    candidates = {}
    try:
        candidates.update(parse_ecostat())
    except Exception as exc:
        print(f"  Ecostat: fetch/parse failed ({exc}), keeping previous")
    for market, url, only in MARKETS:
        try:
            for key, cand in parse_market(market, url, only).items():
                prev = candidates.get(key)
                # Newest report date wins; ties keep the earlier-listed
                # (Kasaragod-first) market.
                if prev is None or cand["date"] > prev["date"]:
                    candidates[key] = cand
        except Exception as exc:  # keep previous rates on any failure
            print(f"  {market}: fetch/parse failed ({exc}), keeping previous")

    changed = []
    for key, cand in candidates.items():
        old = existing.get(key)
        # Update on a newer report date, or a same-date report from a
        # higher-priority market than the stored one (e.g. a Kasaragod
        # report appearing after a Kerala fallback was stored). A
        # same-date lower-priority candidate never overwrites.
        same_date_better = (
            old is not None
            and cand["date"] == old.get("date", "")
            and PRIORITY.get(cand["market"], 99) < PRIORITY.get(old.get("market", ""), 99)
            and (cand["price"] != old.get("price") or cand["market"] != old.get("market"))
        )
        if old is None or cand["date"] > old.get("date", "") or same_date_better:
            existing[key] = cand
            changed.append(f"{key}: {old.get('price') if old else '-'} ({old.get('date') if old else '-'})"
                           f" -> {cand['price']} ({cand['date']}, {cand['market']})")
        else:
            print(f"  {key}: candidate {cand['date']} ({cand['market']}) not newer/better than stored "
                  f"{old.get('date')} ({old.get('market')}), keeping stored ₹{old.get('price')}")

    order = ["arecanutNew", "arecanutOld", "coconut", "pepper", "cocoa"]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    data["crops"] = [existing[k] for k in order if k in existing]
    data["checkedAt"] = now
    data["source"] = ("Arecanut New/Old: Kerala Ecostat Kasaragod district average. "
                      "Coconut/pepper/cocoa: Agmarknet mandi rates (Kasaragod first; "
                      "Kerala fallback). Checked 4x daily; each rate shows its own "
                      "report date. Never invented.")
    if changed:
        data["updatedAt"] = now
    RATES_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if changed:
        print("Updated rates.json:\n  " + "\n  ".join(changed))
    else:
        print("No newer mandi report found; prices unchanged, checkedAt refreshed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
