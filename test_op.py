"""Az OddsPapi-bővítés (röplabda, kézilabda, kosár, hendikep, Altenar) tesztjei: python3 -m unittest test_op"""
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import bot

NOW = datetime(2026, 12, 28, 13, 0, tzinfo=timezone.utc)
KICK = NOW + timedelta(hours=20)


def mkt(mid, *prices):
    return {str(mid): {"outcomes": {str(mid + i): {"players": {"0": {"price": p, "active": True}}}
                                    for i, p in enumerate(prices)}}}


def fixture(slug, *mkts, tid=833, fid="id1"):
    all_m = {}
    for m in mkts:
        all_m.update(m)
    return {"fixtureId": fid, "tournamentId": tid, "participant1Id": 1, "participant2Id": 2,
            "startTime": KICK.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "bookmakerOdds": {slug: {"markets": all_m}}}


# röplabda: 231 = győztes, 2323 = hazai -1.5 szett, 2319 = hazai -2.5 szett
PIN = fixture("pinnacle", mkt(231, 1.40, 3.00), mkt(2323, 1.90, 1.90), mkt(2319, 3.2, 1.33))
SOFT = fixture("bet365", mkt(231, 1.36, 3.00), mkt(2323, 1.85, 1.85))
ALT = fixture("sportaza", mkt(231, 1.35, 2.90), mkt(2323, 1.75, 2.10))
NAMES = {"1": "Tours", "2": "Paris"}


class FakeApi:
    calls = []

    def __init__(self, key, op, limit):
        self.op, self.limit, self.spent = op, limit, 0

    def left(self):
        return self.limit - self.spent

    def get(self, path, paid=True, **p):
        self.spent += paid
        self.op["used"] = self.op.get("used", 0) + paid
        FakeApi.calls.append((path, p.get("bookmaker")))
        if path == "/participants":
            return 200, NAMES
        if path == "/odds-by-tournaments" and "833" in p["tournamentIds"].split(","):
            return 200, [{"pinnacle": PIN, "bet365": SOFT, "sportaza": ALT}[p["bookmaker"]]]
        return 404, ""


class OpTest(unittest.TestCase):
    def event(self):
        return bot.op_event(PIN, "volleyball", PIN, SOFT, NAMES, NOW, ALT)

    def test_market_ids(self):
        m = bot.OP_MK
        self.assertEqual(m["volleyball"]["spreads"][-2.5], (2319, [2319, 2320]))
        self.assertEqual(m["volleyball"]["spreads"][2.5], (2339, [2339, 2340]))
        self.assertEqual(m["handball"]["totals"][55.5], (22108, [22108, 22109]))
        self.assertEqual(m["handball"]["spreads"][-0.5], (22304, [22304, 22305]))
        self.assertEqual(m["basketball"]["totals"][148.5], (11102, [11102, 11103]))
        self.assertEqual(m["basketball"]["spreads"][-11.5], (11410, [11410, 11411]))
        self.assertEqual(m["basketball"]["spreads"][13.5], (11510, [11510, 11511]))

    def test_handicap_sides_and_best_book(self):
        fp, info, best = bot.event_offer(self.event(), NOW)
        self.assertAlmostEqual(fp["spreads|Tours|-1.5"], 0.5)
        self.assertAlmostEqual(fp["spreads|Paris|1.5"], 0.5)
        self.assertEqual(best["spreads|Paris|1.5"], (2.10, bot.OP_ALT_NAME))
        self.assertEqual(best["spreads|Tours|-1.5"][1], "bet365")

    def test_away_handicap_maps_to_home_line(self):
        self.assertEqual(bot.op_oid("volleyball", "spreads", "Paris", 1.5, "Tours", "Paris"), (2323, 2324))
        self.assertEqual(bot.op_oid("volleyball", "spreads", "Tours", -1.5, "Tours", "Paris"), (2323, 2323))
        self.assertEqual(bot.op_oid("volleyball", "spreads", "Tours", 1.5, "Tours", "Paris"), (2335, 2335))

    def test_closing_probability_for_away_handicap(self):
        def snaps(p):
            return {"players": {"0": [{"createdAt": "2026-12-29T08:00:00.000Z", "price": p, "active": True}]}}
        hist = {"id1": {"bookmakers": {"pinnacle": {"markets": {
            "2323": {"outcomes": {"2323": snaps(2.5), "2324": snaps(1.6)}}}}}}}
        p = bot.op_pick_prob(hist, "id1", "volleyball", "spreads", "Paris", 1.5, "Tours", "Paris", KICK)
        self.assertGreater(p, 0.55)

    def test_value_list_only_main_line(self):
        fp, info, _ = bot.event_offer(self.event(), NOW)
        keys = set(bot.main_lines("volleyball_op_833", fp, info))
        self.assertIn("spreads|Paris|1.5", keys)
        self.assertNotIn("spreads|Paris|2.5", keys)
        self.assertEqual(bot.main_lines("soccer_op_187", fp, info), fp)

    def test_labels(self):
        self.assertEqual(bot.tip_label("volleyball_op_833", "spreads", "Paris", 1.5, "Tours", "Paris"),
                         "Paris +1.5 szett-hendikeppel")
        self.assertIn("gól", bot.tip_label("handball_op_157", "totals", "Over", 55.5, "a", "b"))
        self.assertIn("pont", bot.tip_label("basketball_op_227", "totals", "Over", 160.5, "a", "b"))

    def test_budget_counts_extra_calls(self):
        with mock.patch.dict(bot.OP_EXTRA_USED, {"2026-12": 42}, clear=True):
            self.assertEqual(bot.op_budget({"month": "2026-12", "used": 198}, NOW), 0)
            self.assertGreater(bot.op_budget({"month": "2026-12", "used": 124}, NOW), 0)
            self.assertEqual(bot.op_budget({"month": "2027-01", "used": 0}, datetime(2027, 1, 1, tzinfo=timezone.utc)), 3)

    def test_full_run(self):
        FakeApi.calls = []
        state = bot.fresh_state()
        bot.wallets_init(state, NOW)
        last = {g["id"]: "2026-12-28T00:00:00Z" for g in bot.OP_GROUPS}
        state["op"] = {"month": "2026-12", "used": 100, "last": last}
        with mock.patch.object(bot, "OpApi", FakeApi), mock.patch.dict(os.environ, {"ODDSPAPI_KEY": "x"}):
            bot.run_oddspapi(state, NOW)
            bot.wallets_run(state, NOW)
        # egyforma várakozásnál a legfontosabb sportág az első; pinnacle, bet365, nevek, altenar
        self.assertEqual(FakeApi.calls[:4], [("/odds-by-tournaments", "pinnacle"), ("/odds-by-tournaments", "bet365"),
                                             ("/participants", None), ("/odds-by-tournaments", "sportaza")])
        bet = state["open_bets"][0]
        self.assertEqual((bet["pick"], bet["point"], bet["book"], bet["paper"]), ("Paris", 1.5, bot.OP_ALT_NAME, True))
        self.assertLessEqual(bet["odds"], bot.MAX_ODDS)
        sids = {t["sid"] for t in state["shadow"]["open"]}
        self.assertTrue({"terem", "altenar", "alap"} <= sids)
        self.assertEqual(sum(1 for b in state["open_bets"] if b["event"] == "op_id1"), 1)

    def test_shadow_filters(self):
        state = bot.fresh_state()
        ev = bot.op_event(PIN, "volleyball", PIN, fixture("bet365", mkt(2323, 1.75, 2.10)), NAMES, NOW, None)
        fp, info, best = bot.event_offer(ev, NOW)
        bot.shadow_event(state, "volleyball_op_833", ev, KICK, NOW, fp, info, best)
        self.assertNotIn("altenar", {t["sid"] for t in state["shadow"]["open"]})   # a bet365-ár nem számít
        state = bot.fresh_state()
        bot.shadow_event(state, "soccer_op_187", ev, KICK, NOW, fp, info, best)
        self.assertNotIn("terem", {t["sid"] for t in state["shadow"]["open"]})

    def test_results_leave_room_for_odds(self):
        self.assertEqual(bot.op_keep(NOW), bot.OP_ODDS_CALLS)
        self.assertEqual(bot.op_keep(NOW.replace(hour=7)), 0)


if __name__ == "__main__":
    unittest.main()
