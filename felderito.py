"""
OddsPapi felderítő, 4. kör: a bot új OddsPapi-részének próbája valódi adatokon.
Nem küld Telegram-üzenetet, és nem írja a data.json-t. Kb. 4 lekérést használ.
Az eredményt a felderites.txt fájlba írja. A kulcsot sehova nem írja ki.
"""
import json
import os
from datetime import datetime, timedelta, timezone

import bot

KEY = os.environ.get("ODDSPAPI_KEY", "").strip()
OUT = []


def log(*a):
    line = " ".join(str(x) for x in a)
    if KEY:
        line = line.replace(KEY, "***")
    print(line)
    OUT.append(line)


def shape(x, depth=0, maxd=7):
    pad = "  " * depth
    if depth > maxd:
        return pad + "…"
    if isinstance(x, dict):
        keys = list(x.keys())
        lines = [pad + f"{{{len(keys)} kulcs: {', '.join(map(str, keys[:8]))}{' …' if len(keys) > 8 else ''}}}"]
        k = keys[0] if keys else None
        if k is not None:
            v = x[k]
            lines.append(pad + f"  [{k}] ->")
            lines.append(shape(v, depth + 1, maxd) if isinstance(v, (dict, list)) else pad + "  " + str(v)[:80])
        return "\n".join(lines)
    if isinstance(x, list):
        return "\n".join([pad + f"[lista, {len(x)} elem]"] + ([shape(x[-1], depth + 1, maxd)] if x else []))
    return pad + str(x)[:80]


def main():
    now = datetime.now(timezone.utc)
    log("OddsPapi felderítés, 4. kör", now.strftime("%Y-%m-%d %H:%M UTC"))
    op = {"month": now.strftime("%Y-%m"), "used": 0}
    opi = bot.OpApi(KEY, op, 6)

    log("\n== 1. Lezárt Premier League meccsek ==")
    st, fx = opi.get("/fixtures", tournamentId=17, statusId=2,
                     **{"from": (now - timedelta(days=4)).strftime("%Y-%m-%d"), "to": now.strftime("%Y-%m-%d")})
    log("állapot:", st)
    if not isinstance(fx, list) or not fx:
        log(str(fx)[:300])
        return
    f0 = fx[0]
    log({k: f0.get(k) for k in ("fixtureId", "participant1Name", "participant2Name", "startTime", "statusId")})
    fid, start = f0["fixtureId"], bot.parse_iso(f0["startTime"])
    home, away = f0.get("participant1Name"), f0.get("participant2Name")

    log("\n== 2. Záró odds (historical-odds, ingyenes) ==")
    st, hist = opi.get("/historical-odds", paid=False, fixtureId=fid, bookmakers="pinnacle")
    log("állapot:", st, "| méret:", len(json.dumps(hist)) if not isinstance(hist, str) else hist[:200])
    if not isinstance(hist, str):
        log(shape(hist))
        for pick in (home, "Draw", away):
            log("záró valós esély,", pick, ":", bot.op_pick_prob(hist, fid, "soccer", "h2h", pick, None, home, away, start))
        log("2,5 gól felett:", bot.op_pick_prob(hist, fid, "soccer", "totals", "Over", 2.5, home, away, start))

    log("\n== 3. Eredmény (settlements) ==")
    st, se = opi.get("/settlements", fixtureId=fid, outcomeId=101)
    log("állapot:", st)
    log(shape(se) if not isinstance(se, str) else se[:300])
    o = bot.op_dig(bot.op_dig(se, 101, "markets"), 101, "outcomes")
    log("hazai győzelem eredménye:", (bot.op_dig(o, 0, "players") or {}).get("result") if isinstance(se, dict) else "-")

    log("\n== 4. Élő oddsok átalakítása (jégkorong csoport) ==")
    g = next(g for g in bot.OP_GROUPS if g["id"] == "hoki")
    tids = ",".join(str(t) for t in g["t"])
    st, pin = opi.get("/odds-by-tournaments", tournamentIds=tids, bookmaker="pinnacle")
    st2, soft = opi.get("/odds-by-tournaments", tournamentIds=tids, bookmaker="bet365")
    log("állapot:", st, st2)
    soft = {x.get("fixtureId"): x for x in soft} if isinstance(soft, list) else {}
    n = ok = 0
    for x in (pin if isinstance(pin, list) else [])[:40]:
        names = {str(x["participant1Id"]): f"H{x['participant1Id']}", str(x["participant2Id"]): f"V{x['participant2Id']}"}
        ev = bot.op_event(x, "icehockey", x, soft.get(x.get("fixtureId")), names, now)
        if not ev:
            continue
        n += 1
        offer = bot.event_offer(ev, now)
        if offer:
            ok += 1
            fp, info, best = offer
            if ok <= 3:
                log(" ", ev["commence_time"], "| valós esélyek:", {k: round(v, 3) for k, v in fp.items()},
                    "| bet365:", {k: v[0] for k, v in best.items()})
    log(f"átalakított meccs: {n}, ebből értékelhető (van Pinnacle-ár): {ok}")
    log("\nfelhasznált fizetős hívás:", op["used"])


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        log("HIBA:", traceback.format_exc())
    finally:
        with open("felderites.txt", "w", encoding="utf-8") as f:
            f.write("\n".join(OUT) + "\n")
