"""
Kulcspróba: megvan-e és működik-e a PINNODDS_KEY és a MOVIODDS_KEY titok.
A napló nyilvános, ezért csak állapotkódot, darabszámot és mezőneveket ír ki, a válasz szövegét és a kulcsot soha.
"""
import gzip
import json
import os
import time
import urllib.error
import urllib.request
from collections import Counter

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


def main():
    """Szerkezeti próba: piacnevek sportáganként, 1-1 mintameccs."""
    pk, mk = os.environ["PINNODDS_KEY"].strip(), os.environ["MOVIODDS_KEY"].strip()
    for sport, sid in (("basketball", 3), ("ice_hockey", 4), ("tennis", 2), ("soccer", 1), ("american_football", 5),
                       ("baseball", 6), ("rugby_league", 7), ("rugby_union", 7), ("mma", 8), ("esports", 11)):
        c1, p = call(PINN + f"markets?sport_id={sid}&event_type=prematch", "x-portal-apikey", pk)
        c2, m = call(MOVI + f"odds?sport={sport}", "X-API-Key", mk)
        if not p or not m:
            print("==", sport, c1, c2)
            continue
        pe, me = p["events"], [x for x in m["matches"] if not x.get("in_play")]
        print(f"== {sport}: Pinnacle {len(pe)}, bet365 {len(m['matches'])}, ebből kezdés előtt {len(me)}, "
              f"méret {len(json.dumps(m)) // 1000} kB, 48 órán belül P",
              sum((bot.parse_iso(x["starts"]) - bot.utcnow()).total_seconds() < 172800 for x in pe))
        c = Counter((q.get("group_name"), "HAZAI" if q.get("side") == x["home"] else "VENDEG" if q.get("side") == x["away"]
                     else str(q.get("side"))[:12], q.get("line") if not q.get("handicap") and not any(ch.isdigit() for ch in str(q.get("line"))) else "vonal",
                     "hcp" if q.get("handicap") else "-") for x in me for q in x.get("quotes", []))
        for k, n in c.most_common(16):
            print("   ", n, k)
        print("  kor (mp):", sorted(x.get("polled_age_s", -1) for x in me)[::max(1, len(me) // 6)])
        print("  liga P:", Counter(x["league_name"] for x in pe).most_common(14))
        print("  liga B:", Counter(x["league"] for x in me).most_common(14))
        print("  period:", Counter((k, v.get("description")) for x in pe for k, v in x["periods"].items()).most_common(4))
        n = 0
        for a in pe:
            for b in me:
                if n < 2 and b.get("kickoff_utc") == a["starts"] and bot.pf_same(a["home"], b["home"]) and bot.pf_same(a["away"], b["away"]):
                    n += 1
                    n0 = a["periods"].get("num_0", {})
                    print("  PÁR:", a["league_name"], "|", b["league"], "|", a["home"], "-", a["away"], "|", b["home"], "-", b["away"])
                    print("    P:", {k: n0.get(k) if k == "money_line" else {l: (v.get("home", v.get("over")), v.get("away", v.get("under"))) for l, v in list((n0.get(k) or {}).items())[:5]}
                                      for k in ("money_line", "spreads", "totals")})
                    print("    B:", [[q.get(k) for k in ("group_name", "side", "line", "handicap", "odds_dec", "suspended")] for q in b["quotes"]][:14])
        if sid in (2, 3, 4):
            _, r = call(MOVI + f"results?sport={sport}", "X-API-Key", mk)
            rr = (r or {}).get("results", [])
            print("  eredmény:", len(rr), [(x["league"], x["final_score"], len(x.get("periods") or [])) for x in rr[:5]])
        time.sleep(3)


if __name__ == "__main__":
    main()
