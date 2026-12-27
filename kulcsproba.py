"""
Próbafutás a PinnOdds + MoviOdds forrással, MENTÉS NÉLKÜL: működnek-e a kulcsok, hány meccs párosítható,
milyen tippek születnének, és a tegnapi meccsek záró oddsa és végeredménye összepárosítható-e.
A napló nyilvános: a kulcsot, a hibaválaszok szövegét és a teljes oddslistát sosem írja ki.
"""
from collections import Counter
from datetime import timedelta

import bot


def main():
    now, state = bot.utcnow(), bot.load_state()
    state["notes"], before = [], len(state["open_bets"])
    bot.wallets_init(state, now)
    bot.run_pinnmovi(state, now)
    print("\n".join(state["notes"]))
    new = [b for b in state["open_bets"][before:] if bot.is_nv(b["sport"])]
    print("Új próbatippek:", Counter(b["sport"] for b in new))
    print("Piacok:", Counter((b["sport"], b["mk"]) for b in new))
    print("Előny:", sorted(b["edge"] for b in new))
    for b in new[:25]:
        print("  ", b["commence"], b["market"], "|", b["home"], "-", b["away"], "|", b["tip"], b["odds"], f"{b['edge']:+.1%}")
    print("Árnyéktipp:", len(state["shadow"]["open"]), "értéklista:", Counter(v["sport"] for v in state["value_list"]))

    api = bot.NvApi(state, now)
    for kind, cfg in bot.NV_SPORTS.items():
        frm = now - timedelta(hours=30)
        st, d = api.get("pinn", "closing", sport_id=cfg["pid"], limit=500, **{
            "from": frm.strftime("%Y-%m-%dT%H:%M:%SZ"), "to": (now - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")})
        st2, text = api.get("movi", "results", max_bytes=bot.NV_RESULT_BYTES, sport=cfg["movi"])
        res = bot.nv_parse_results(text or "")
        evs, got, close, exp, won = (d or {}).get("events") or [], Counter(), 0, 0.0, 0
        for e in evs:
            x = {"mk": "h2h", "pick": e["home"], "point": None, "home": e["home"], "away": e["away"], "commence": e["starts"],
                 "league": e.get("league_name")}
            p = bot.nv_close_prob(e, x)
            r, _ = bot.nv_result(x, res, kind)
            close += bool(p)
            got[r] += 1
            if p and r in ("win", "loss"):
                exp, won = exp + max(p, 1 - p), won + ((p >= 0.5) == (r == "win"))
        print(f"{kind}: {st}/{st2}, záró meccs {len(evs)}, győztes-záróval {close}, eredmény {len(res)} beolvasva"
              f" ({res[-1].get('finished_at') if res else '-'}-ig vissza), párosítva: {dict(got)}; esélyes nyert: {won}, várható: {exp:.1f}")


if __name__ == "__main__":
    main()
