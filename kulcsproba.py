"""
Kulcspróba: megvan-e és működik-e a PINNODDS_KEY és a MOVIODDS_KEY titok.
A napló nyilvános, ezért csak állapotkódot, darabszámot és mezőneveket ír ki, a válasz szövegét és a kulcsot soha.
"""
import difflib
import gzip
import json
import os
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import timezone

import bot

PINN = "https://pinnodds.com/kit/v1/"
MOVI = "https://moviodds.com/"
TESTS = {
    "PINNODDS_KEY": ("x-portal-apikey", [
        ("röplabda", PINN + "markets?sport_id=14&event_type=prematch"),
        ("kézilabda", PINN + "markets?sport_id=15&event_type=prematch"),
        ("kosár", PINN + "markets?sport_id=3&event_type=prematch"),
        ("röplabda záró", PINN + "closing?sport_id=14&limit=100")]),
    "MOVIODDS_KEY": ("X-API-Key", [
        ("röplabda", MOVI + "odds?sport=volleyball"),
        ("kézilabda", MOVI + "odds?sport=handball"),
        ("kosár", MOVI + "odds?sport=basketball"),
        ("röplabda eredmény", MOVI + "results?sport=volleyball")]),
}


def shape(x, depth=0):
    """Csak a szerkezet: mezőnevek és típusok, értékek nélkül."""
    if depth > 6:
        return "..."
    if isinstance(x, dict):
        return {k: shape(v, depth + 1) for k, v in list(x.items())[:25]}
    if isinstance(x, list):
        return [len(x), shape(x[0], depth + 1)] if x else [0]
    return type(x).__name__


def call(url, header, key):
    req = urllib.request.Request(url, headers={header: key, "Accept-Encoding": "gzip", "User-Agent": "fogado-bot"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return r.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:  # a hibaüzenet szövege nem kerül a naplóba
        return type(e).__name__, None


def norm(s):
    return bot.norm(s or "")


def main():
    """Szerkezeti próba: piacnevek és párosíthatóság. Oddsokat csak 2 mintameccsről ír ki."""
    pk, mk = os.environ["PINNODDS_KEY"].strip(), os.environ["MOVIODDS_KEY"].strip()
    for sport, sid in (("volleyball", 14), ("handball", 15), ("basketball", 3), ("ice_hockey", 4)):
        _, p = call(PINN + f"markets?sport_id={sid}&event_type=prematch", "x-portal-apikey", pk)
        _, m = call(MOVI + f"odds?sport={sport}", "X-API-Key", mk)
        pe, me = p["events"], [x for x in m["matches"] if not x.get("in_play")]
        print(f"== {sport}: Pinnacle {len(pe)}, bet365 {len(m['matches'])}, ebből kezdés előtt {len(me)}, oddsszal",
              sum(bool(x.get("quotes")) for x in me))
        c = Counter((q.get("group_id"), q.get("group_name"), "HAZAI" if q.get("side") == x["home"] else "VENDÉG" if q.get("side") == x["away"] else q.get("side"), q.get("phase"), "vonal" if q.get("line") else "-",
                     "hcp" if q.get("handicap") else "-") for x in me for q in x.get("quotes", []))
        for k, n in c.most_common(25):
            print("   ", n, k)
        print("  friss (mp):", sorted(x.get("polled_age_s") or -1 for x in me)[::max(1, len(me) // 6)])
        print("  liga P:", Counter(x["league_name"] for x in pe).most_common(12))
        print("  liga B:", Counter(x["league"] for x in me).most_common(12))
        print("  parent:", sum(bool(x.get("parent_id")) for x in pe), "period kulcsok:",
              Counter(k for x in pe for k in x["periods"]))
        pairs = 0
        for a in pe:
            t = bot.parse_iso(a["starts"])
            cand = [b for b in me if b.get("kickoff_utc") and bot.parse_iso(b["kickoff_utc"])
                    and abs((bot.parse_iso(b["kickoff_utc"]).replace(tzinfo=timezone.utc) - t.replace(tzinfo=timezone.utc)).total_seconds()) <= 1800]
            r = [b for b in cand if bot.pf_same(a["home"], b["home"]) and bot.pf_same(a["away"], b["away"])]
            if len(r) == 1:
                pairs += 1
                if pairs <= 2:
                    print("  PÁR:", a["home"], "-", a["away"], a["starts"], "|", r[0]["home"], "-", r[0]["away"], r[0]["kickoff_utc"])
                    n0 = a["periods"].get("num_0", {})
                    print("    P:", json.dumps({k: n0.get(k) for k in ("status", "description", "money_line", "spreads", "totals")})[:900])
                    print("    B:", [[q.get(k) for k in ("group_name", "label", "side", "line", "handicap", "odds_dec", "suspended", "ts")] for q in r[0]["quotes"]][:12])
            elif pairs < 200 and cand:
                print("  nincs pár:", a["league_name"], a["home"], "-", a["away"], "|", sorted((b["home"] + " - " + b["away"] for b in cand), key=lambda n: -difflib.SequenceMatcher(None, n.lower(), (a["home"] + " - " + a["away"]).lower()).ratio())[:2]) if sid != 3 or a["event_id"] % 9 == 0 else None
        print("  párosítva:", pairs, "/", len(pe))
        _, r = call(MOVI + f"results?sport={sport}", "X-API-Key", mk)
        rr = r["results"]
        print("  eredmények:", len(rr), Counter(x["status"] for x in rr), min(x["finished_at"] for x in rr), max(x["finished_at"] for x in rr))
        print("   minta:", [(x["league"], x["final_score"], x["periods"], x["finished_at"]) for x in rr[:2] + rr[-1:]])
        time.sleep(3)


if __name__ == "__main__":
    main()
