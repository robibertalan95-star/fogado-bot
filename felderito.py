"""
Felderítő, 6. kör: a PinnFeed kulcs és adatformátum próbája (foci + tenisz).
Nem küld Telegram-üzenetet, nem írja a data.json-t. Kb. 4 PinnFeed-hívás (napi keret: 1000).
Eredmény: felderites.txt. A kulcsot sehova nem írja ki.
"""
import json
import os
from datetime import datetime, timezone

import bot

KEY = os.environ.get("PINNFEED_KEY", "").strip()
OUT = []


def log(*a):
    line = " ".join(str(x) for x in a)
    if KEY:
        line = line.replace(KEY, "***")
    print(line)
    OUT.append(line)


def main():
    now = datetime.now(timezone.utc)
    log("PinnFeed felderítés", now.strftime("%Y-%m-%d %H:%M UTC"))
    if not KEY:
        log("HIBA: nincs PINNFEED_KEY titok beállítva a GitHubon.")
        return
    pf = {}
    st, sp = bot.pf_get(KEY, pf, "/v1/sports")
    log("sportok:", st, json.dumps(sp, ensure_ascii=False)[:1500])
    for sport in bot.PF_SPORTS:
        st, d = bot.pf_get(KEY, pf, "/v1/odds", sport=sport, live="prematch", main="true",
                           market="moneyline,total", limit=2)
        log(f"\n== {sport} minta ==", st)
        log(json.dumps(d, ensure_ascii=False)[:3000])
    state = {"notes": []}
    events = bot.pf_fetch(state, now)
    log("\nfeldolgozott meccsek (48 órán belül):", len(events), "| megjegyzés:", state["notes"])
    for e in events[:8]:
        log(" ", e["kind"], e["start"].strftime("%m-%d %H:%M"), e["league"], "|", e["home"], "-", e["away"],
            "|", {k: round(v, 3) for k, v in e["h2h"].items()}, "| gól:", {f"{k[0]} {k[1]}": round(v, 3) for k, v in list(e["tot"].items())[:2]})
    st2 = {"value_list": [], "close_hist": {}, "open_bets": []}
    rows = bot.pf_value_rows(st2, events, now)
    log("értéklista-sorok:", len(rows))
    from collections import Counter
    log("limitek:", Counter(int(e.get("limit", 0)) for e in events).most_common(12))
    log("bajnokságok a sorokban:", Counter(r["market"].split(" – ")[0] for r in rows).most_common(25))
    for r in rows[:6]:
        log(" ", r["market"], "|", r["home"], "-", r["away"], "|", r["tip"], "| min.", r["min_odds"])
    log("hívások:", state.get("pf", {}).get("used"), "+", pf.get("used"))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        log("HIBA:", traceback.format_exc())
    finally:
        with open("felderites.txt", "w", encoding="utf-8") as f:
            f.write("\n".join(OUT) + "\n")
