"""Weekly trade-data updater for Export Manager (runs free on GitHub Actions).

For every HS 6-digit code in catalog.json it fetches from UN Comtrade:
  * imp: the world's top importing countries (imports from the World)
  * exp: India's top buyer countries (India's exports by partner)
for the latest 3 years that have enough countries reporting, and writes
trade/chNN.json plus trade/meta.json. Needs a free UN Comtrade key in the
COMTRADE_KEY secret (free tier: 500 calls/day; this uses about 90).
"""
import json, os, sys, time, datetime, urllib.request, urllib.parse, urllib.error
from collections import defaultdict

KEY = os.environ.get("COMTRADE_KEY", "").strip()
BASE = os.environ.get("COMTRADE_BASE", "https://comtradeapi.un.org/data/v1/get/C/A/HS")
ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "trade")
BATCH = int(os.environ.get("BATCH", "20"))
TOP = 20
AGG = {0, 97, 472, 527, 568, 577, 636, 637, 837, 838, 839, 849, 879, 899}
INDIA = {699, 356}

def get(params):
    q = dict(params)
    q.update({"customsCode": "C00", "motCode": "0", "partner2Code": "0", "includeDesc": "false"})
    url = BASE + "?" + urllib.parse.urlencode(q)
    for attempt in range(5):
        req = urllib.request.Request(url, headers={"Ocp-Apim-Subscription-Key": KEY, "User-Agent": "export-manager-updater"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.load(r)
            time.sleep(1.2)
            if data.get("error"):
                print("API error:", data["error"], file=sys.stderr)
            return data.get("data") or []
        except urllib.error.HTTPError as e:
            if e.code in (429, 503):
                wait = 10 * (attempt + 1)
                print(f"HTTP {e.code}, waiting {wait}s", file=sys.stderr); time.sleep(wait); continue
            if e.code in (401, 403):
                sys.exit("Comtrade refused the key (HTTP %d). Check the COMTRADE_KEY secret." % e.code)
            print("HTTP", e.code, url, file=sys.stderr); time.sleep(3)
        except Exception as e:
            print("Network error:", e, file=sys.stderr); time.sleep(5)
    return None

def main():
    if not KEY and "comtradeapi.un.org" in BASE:
        sys.exit("Missing COMTRADE_KEY secret. Get a free key at comtradedeveloper.un.org.")
    cat = json.load(open(os.path.join(ROOT, "catalog.json"), encoding="utf-8"))["items"]
    codes = sorted(cat)
    y = datetime.date.today().year
    periods = ",".join(str(p) for p in range(y - 4, y + 1))  # e.g. 2022..2026; keep latest 3 with data
    imp = defaultdict(lambda: defaultdict(list))   # code -> year -> rows
    exp = defaultdict(lambda: defaultdict(list))
    wld = defaultdict(dict)
    reporters = defaultdict(set)
    calls = 0; failed = 0
    for i in range(0, len(codes), BATCH):
        chunk = codes[i:i + BATCH]; cs = ",".join(chunk)
        rows = get({"period": periods, "cmdCode": cs, "flowCode": "M", "partnerCode": "0"}); calls += 1
        if rows is None: failed += 1
        for r in rows or []:
            c = int(r.get("reporterCode") or 0)
            if c in AGG or c in INDIA: continue
            yr = str(r.get("period")); v = float(r.get("primaryValue") or 0); kg = float(r.get("netWgt") or 0)
            if v <= 0: continue
            imp[r["cmdCode"]][yr].append([c, round(v / 1e3, 1), round(kg / 1e3, 1)])
            reporters[yr].add(c)
        rows = get({"reporterCode": "699", "period": periods, "cmdCode": cs, "flowCode": "X"}); calls += 1
        if rows is None: failed += 1
        for r in rows or []:
            p = int(r.get("partnerCode") or 0); yr = str(r.get("period"))
            v = float(r.get("primaryValue") or 0); kg = float(r.get("netWgt") or 0)
            if p == 0: wld[r["cmdCode"]][yr] = round(v / 1e3, 1); continue
            if p in AGG or v <= 0: continue
            exp[r["cmdCode"]][yr].append([p, round(v / 1e3, 1), round(kg / 1e3, 1)])
        print(f"{min(i + BATCH, len(codes))}/{len(codes)} codes", flush=True)
    if failed > len(codes) / BATCH:
        sys.exit("Too many failed calls; keeping the old data.")
    # latest 3 years with broad reporting (at least 60 countries)
    good = sorted([yr for yr, s in reporters.items() if len(s) >= 60], reverse=True)[:3]
    years = sorted(good)
    if not years:
        sys.exit("No year had enough data; keeping the old data.")
    os.makedirs(OUT, exist_ok=True)
    by_ch = defaultdict(dict)
    for c in codes:
        e = {"imp": {}, "exp": {}, "wld": {}}
        for yr in years:
            if imp[c].get(yr): e["imp"][yr] = sorted(imp[c][yr], key=lambda x: -x[1])[:TOP]
            if exp[c].get(yr): e["exp"][yr] = sorted(exp[c][yr], key=lambda x: -x[1])[:TOP]
            if yr in wld[c]: e["wld"][yr] = wld[c][yr]
        by_ch[c[:2]][c] = e
    for ch, d in by_ch.items():
        with open(os.path.join(OUT, f"ch{ch}.json"), "w", encoding="utf-8") as f:
            json.dump(d, f, separators=(",", ":"))
    meta = {"updated": datetime.date.today().isoformat(), "years": years,
            "countries_reporting": {yr: len(reporters[yr]) for yr in sorted(reporters)},
            "calls": calls, "source": "UN Comtrade (annual, HS, USD thousand; tonnes)"}
    json.dump(meta, open(os.path.join(OUT, "meta.json"), "w"), indent=1)
    # official country names (no key needed)
    try:
        with urllib.request.urlopen("https://comtradeapi.un.org/files/v1/app/reference/partnerAreas.json", timeout=60) as r:
            ref = json.load(r)
        names = {str(x["id"]): x["text"] for x in ref.get("results", []) if "id" in x and "text" in x}
        if names:
            json.dump(names, open(os.path.join(OUT, "names.json"), "w", encoding="utf-8"), ensure_ascii=False)
    except Exception as e:
        print("Country names not updated:", e, file=sys.stderr)
    print("Done:", meta)

if __name__ == "__main__":
    main()
