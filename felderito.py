"""
Felderítő, 12. kör: piac- és bajnokság-azonosítók a röplabda, kézilabda és kosárlabda bővítéséhez.
Csak a futási naplóba ír (a felderites.txt-t nem módosítja). 4 hívás a havi keretből.
"""
import json
import os

import bot


def main():
    opi = bot.OpApi(os.environ.get("ODDSPAPI_KEY", "").strip(), {}, 4)
    st, mk = opi.get("/markets")
    if st != 200:
        return print("markets", st, str(mk)[:200])
    for sid in (23, 22, 11):
        for m in mk:
            if m.get("sportId") != sid or m.get("playerProp") or m.get("period") not in ("fulltime", "result") \
                    or m.get("marketType") not in ("moneyline", "1x2", "totals", "spreads"):
                continue
            h = float(m.get("handicap") or 0)
            if m["marketType"] in ("totals", "spreads") and not bot.half(h):
                continue
            print("MK", json.dumps([sid, m["marketType"], m["period"], h, m["marketId"],
                                    [[o["outcomeId"], o["outcomeName"]] for o in m["outcomes"]], m["marketName"]]))
    for sid in (23, 22, 11):
        st, ts = opi.get("/tournaments", sportId=sid)
        if st != 200:
            print("tournaments", sid, st, str(ts)[:200])
            continue
        busy = [t for t in ts if (t.get("futureFixtures") or 0) + (t.get("upcomingFixtures") or 0) > 0]
        for t in sorted(busy, key=lambda t: -(t.get("futureFixtures") or 0) - (t.get("upcomingFixtures") or 0))[:70]:
            print("TR", json.dumps([sid, t.get("tournamentId"), t.get("categoryName"), t.get("tournamentName"),
                                    t.get("upcomingFixtures"), t.get("futureFixtures")], ensure_ascii=False))


if __name__ == "__main__":
    main()
