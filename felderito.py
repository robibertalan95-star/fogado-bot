"""
Felderítő, 13. kör: a röplabda-, kézilabda- és kosárbővítés próbája valódi adaton. Üres állapottal futtatja a bot
OddsPapi-részét, semmit nem ment és nem küld; csak a futási naplóba ír. Legfeljebb 8 hívás a havi keretből.
"""
from datetime import datetime, timezone

import bot


def main():
    now = datetime.now(timezone.utc)
    state = bot.fresh_state()
    bot.wallets_init(state, now)
    bot.OP_GROUPS[:] = [g for g in bot.OP_GROUPS if g["id"] in ("kosar", "roplabda_n")]
    bot.op_budget = lambda op, now: op.setdefault("month", now.strftime("%Y-%m")) and 8
    seen = []
    orig = bot.op_event

    def spy(*a):
        ev = orig(*a)
        if ev:
            seen.append(ev)
        return ev
    bot.op_event = spy
    bot.run_oddspapi(state, now)
    print("NOTE", state["notes"])
    for ev in seen[:6]:
        print("EV", ev["home_team"], "-", ev["away_team"], ev["commence_time"])
        for b in ev["bookmakers"]:
            print("  ", b["title"], {m["key"]: [(o["name"][:12], o.get("point"), o["price"]) for o in m["outcomes"]][:8]
                                     for m in b["markets"]})
    print("BETS", [(b["market"], b["home"], b["away"], b["tip"], b["odds"], b["book"], b["edge"]) for b in state["open_bets"]])
    print("ARNYEK", [(t["sid"], t["home"], t["pick"], t["point"], t["odds"]) for t in state["shadow"]["open"]])
    print("ERTEKLISTA", len(state["value_list"]), state["value_list"][:3])


if __name__ == "__main__":
    main()
