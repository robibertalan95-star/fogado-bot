"""
OddsPapi felderítő, 5. kör: további sportágak (kézilabda, röplabda stb.) bajnokságai,
fő piacai és Pinnacle-lefedettsége. Kb. 8 lekérést használ. Eredmény: felderites.txt.
"""
import json
import os
from collections import Counter
from datetime import datetime, timezone

import bot

KEY = os.environ.get("ODDSPAPI_KEY", "").strip()
OUT = []
WANT = ("handball", "volleyball", "baseball", "american football", "futsal", "rugby", "snooker", "darts", "mma",
        "boxing", "cricket", "aussie", "floorball", "bandy", "water polo", "esport", "counter", "league of legends")


def log(*a):
    line = " ".join(str(x) for x in a)
    if KEY:
        line = line.replace(KEY, "***")
    print(line)
    OUT.append(line)


def main():
    now = datetime.now(timezone.utc)
    log("OddsPapi felderítés, 5. kör", now.strftime("%Y-%m-%d %H:%M UTC"))
    op = {"month": now.strftime("%Y-%m"), "used": 0}
    opi = bot.OpApi(KEY, op, 10)
    st, sports = opi.get("/sports")
    log("állapot:", st)
    pick = []
    for s in sports if isinstance(sports, list) else []:
        log(" ", s.get("sportId"), s.get("slug"), s.get("sportName"))
        if any(w in str(s.get("sportName", "")).lower() for w in ("handball", "volleyball")) and len(pick) < 2:
            if "beach" not in str(s.get("sportName", "")).lower():
                pick.append(s.get("sportId"))
    log("kiválasztva:", pick)
    st, mk = opi.get("/markets")
    if isinstance(mk, list):
        per = Counter()
        for m in mk:
            if m.get("sportId") in pick and not m.get("playerProp") and m.get("marketType") in ("1x2", "moneyline", "totals"):
                key = (m.get("sportId"), m.get("marketType"), m.get("period"))
                if per[key] < 3:
                    log("  piac:", json.dumps(m, ensure_ascii=False)[:300])
                per[key] += 1
        log("piacfajták:", per.most_common(20))
    for sid in pick:
        log(f"\n== sport {sid}: bajnokságok ==")
        st, tours = opi.get("/tournaments", sportId=sid)
        busy = sorted([t for t in tours if (t.get("futureFixtures") or 0) + (t.get("upcomingFixtures") or 0) > 0],
                      key=lambda t: -((t.get("upcomingFixtures") or 0) * 50 + (t.get("futureFixtures") or 0))) if isinstance(tours, list) else []
        for t in busy[:25]:
            log(" ", t.get("tournamentId"), "|", t.get("categoryName"), "-", t.get("tournamentName"),
                "| közelgő:", t.get("upcomingFixtures"), "| jövőbeli:", t.get("futureFixtures"))
        for chunk in (busy[:5], busy[5:10]):
            tids = ",".join(str(t["tournamentId"]) for t in chunk)
            if not tids:
                continue
            st, pin = opi.get("/odds-by-tournaments", tournamentIds=tids, bookmaker="pinnacle")
            log("pinnacle", tids, "->", st, "| meccsek:", len(pin) if isinstance(pin, list) else str(pin)[:120])
            if isinstance(pin, list):
                c = Counter()
                byt = Counter(fx.get("tournamentId") for fx in pin)
                for fx in pin:
                    for b in (fx.get("bookmakerOdds") or {}).values():
                        c.update((b.get("markets") or {}).keys())
                log("   bajnokságonként:", dict(byt), "| leggyakoribb piacok:", c.most_common(8))
    log("felhasznált hívás:", op["used"])


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        log("HIBA:", traceback.format_exc())
    finally:
        with open("felderites.txt", "w", encoding="utf-8") as f:
            f.write("\n".join(OUT) + "\n")
