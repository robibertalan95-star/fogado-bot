"""A PinnOdds + MoviOdds forrás tesztjei: python3 -m unittest test_nv"""
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import bot

NOW = datetime(2026, 12, 28, 13, 0, tzinfo=timezone.utc)
KICK = "2026-12-28T18:00:00Z"
LATER = NOW + timedelta(hours=10)


def q(group, side, line, price, hcp=None, **kw):
    return dict(group_name=group, side=side, line=line, handicap=hcp, odds_dec=price, **kw)


def pinn(home="Volley Vallefoglia", away="Millenium Brescia", league="Italy - Serie A1 Women", eid=7, **kw):
    n0 = {"status": "open", "money_line": {"home": 1.90, "away": 1.90, "draw": None},
          "spreads": {"-1.5": {"hdp": -1.5, "home": 2.80, "away": 1.42}, "1": {"hdp": 1, "home": 1.6, "away": 2.2}},
          "totals": {"4.5": {"points": 4.5, "over": 2.5, "under": 1.5}}}
    return {"event_id": eid, "league_name": league, "starts": KICK, "home": home, "away": away, "parent_id": None,
            "periods": {"num_0": dict(n0, **kw)}}


def movi(home="Vallefoglia (W)", away="Brescia (W)", league="Italy A1 Women", age=10, price=2.10):
    return {"home": home, "away": away, "league": league, "kickoff_utc": KICK, "in_play": False, "polled_age_s": age,
            "quotes": [q("Winner", home, "Winner", price), q("Winner", away, "Winner", 1.72),
                       q("Line", home, "-1.5", 2.75, "-1.5"), q("Line", away, "+1.5", 1.40, "+1.5"),
                       q("Total", "Over", "184.5", 1.83, "184.5"), q("Total", "Under", "184.5", 1.83, "184.5")]}


def result(final, home="Vallefoglia (W)", away="Brescia (W)", league="Italy A1 Women", **kw):
    return dict({"home": home, "away": away, "league": league, "final_score": final, "status": "finished",
                 "finished_at": "2026-12-28T20:00:00Z"}, **kw)


class FakeNv(bot.NvApi):
    closing, results, calls = [], [], []

    def get(self, who, path, max_bytes=None, **p):
        FakeNv.calls.append((who, path))
        self.nv[who] += 1
        if path == "closing":
            return 200, {"events": FakeNv.closing, "next": None}
        if path == "results":
            return 200, json.dumps({"sport": "x", "results": FakeNv.results, "source": "y"})
        ok = p.get("sport_id") == 14 or p.get("sport") == "volleyball"
        return 200, {"events": [pinn()] if ok else []} if who == "pinn" else {"matches": [movi()] if ok else []}


class NvTest(unittest.TestCase):
    def tip(self, **kw):
        return dict({"mk": "h2h", "pick": "Volley Vallefoglia", "point": None, "commence": KICK,
                     "home": "Volley Vallefoglia", "away": "Millenium Brescia",
                     "league": "Röplabda: Italy - Serie A1 Women"}, **kw)

    def test_names(self):
        self.assertEqual(bot.nv_name_score("SWD Powervolleys Duren", "SWD Düren"), 2)
        self.assertEqual(bot.nv_name_score("Altafratte", "Padova (W)"), 0)
        self.assertEqual(bot.nv_name_score("Real Madrid", "Real Madrid B"), 0)
        self.assertEqual(bot.nv_name_score("Germany U20", "Germany"), 0)
        self.assertEqual(bot.nv_pair_score("Ohio", "Michigan State", "Michigan State", "Ohio"), (6, True))
        self.assertEqual(bot.nv_pair_score("Reggio Calabria", "Luck Volley Palmi", "Reggio Calabria", "Catania")[0], 0)

    def test_match_needs_same_gender_time_and_unique(self):
        self.assertIsNotNone(bot.nv_match(pinn(), [movi()])[0])
        self.assertIsNone(bot.nv_match(pinn(), [movi("Vallefoglia", "Brescia", "Italy A1")])[0])
        self.assertIsNone(bot.nv_match(pinn(), [dict(movi(), kickoff_utc="2026-12-28T20:00:00Z")])[0])
        self.assertIsNone(bot.nv_match(pinn(), [movi(), movi()])[0])

    def test_volleyball_points_total_never_used(self):
        evs, n = bot.nv_events([pinn()], [movi()], "volleyball", NOW)
        self.assertEqual(n, 1)
        self.assertEqual({m["key"] for b in evs[0]["bookmakers"] for m in b["markets"]}, {"h2h", "spreads"})
        _, info, best = bot.event_offer(evs[0], NOW)
        self.assertEqual(best["spreads|Volley Vallefoglia|-1.5"][0], 2.75)
        self.assertNotIn("spreads|Volley Vallefoglia|1", info)   # egész vonal nem kell

    def test_swapped_sides(self):
        evs, _ = bot.nv_events([pinn()], [movi("Brescia (W)", "Vallefoglia (W)")], "volleyball", NOW)
        self.assertEqual(bot.event_offer(evs[0], NOW)[2]["h2h|Millenium Brescia|"][0], 2.10)

    def test_stale_or_disagreeing_prices_are_dropped(self):
        self.assertEqual(bot.nv_events([pinn()], [movi(age=5000)], "volleyball", NOW)[1], 0)
        self.assertEqual(bot.nv_events([pinn()], [movi(price=5.0)], "volleyball", NOW)[1], 0)

    def test_quotes(self):
        self.assertIsNone(bot.nv_quote(q("Game 3-Way", "x", "Line (Incl. Tie)", 2, "-1"), "handball"))
        self.assertEqual(bot.nv_quote(q("Game", "x", "Line", 2, "-6.5"), "handball"), ("spreads", -6.5))
        self.assertEqual(bot.nv_quote(q("Handicap 2-Way", "x", "+0.5", 2), "soccer"), ("spreads", 0.5))
        self.assertIsNone(bot.nv_quote(q("Full Time Result", None, None, 2), "soccer"))

    def test_scores(self):
        sc = bot.nv_score_of
        self.assertEqual(sc({"final_score": "17-25,25-23,25-22,25-21"}, "volleyball"), (3, 1))
        self.assertIsNone(sc({"final_score": "25-20,10-8"}, "volleyball"))
        self.assertIsNone(sc({"final_score": "3-2", "periods": [{"score": "1-1"}] * 3}, "soccer"))
        self.assertEqual(sc({"final_score": "88-79", "periods": [{"score": "20-20"}] * 5}, "basketball"), (88, 79))
        x = self.tip()
        self.assertIsNone(bot.nv_outcome(x, 3, 3, "icehockey"))
        self.assertEqual(bot.nv_outcome(x, 20, 20, "rugby"), "push")
        self.assertEqual(bot.nv_outcome(dict(x, mk="totals", pick="Over", point=6.5), 3, 3, "icehockey"), "win")

    def test_result_lookup(self):
        x = self.tip()
        self.assertEqual(bot.nv_result(x, [result("25-20,25-20,25-20")], "volleyball"), ("win", "3-0"))
        swapped = result("25-20,25-20,25-20", "Brescia (W)", "Vallefoglia (W)")
        self.assertEqual(bot.nv_result(x, [swapped], "volleyball"), ("loss", "0-3"))
        men = result("25-20,25-20,25-20", "Vallefoglia", "Brescia", "Italy A1")
        self.assertEqual(bot.nv_result(x, [men], "volleyball"), (None, None))

    def test_truncated_results(self):
        text = json.dumps({"count": 2, "results": [{"a": 1}, {"b": [1, 2]}, {"c": 3}]})
        self.assertEqual(len(bot.nv_parse_results(text)), 3)
        self.assertEqual(bot.nv_parse_results(text[:-8]), [{"a": 1}, {"b": [1, 2]}])
        self.assertEqual(bot.nv_parse_results("{}"), [])

    def test_close_prob(self):
        c = {"periods": {"num_0": {"spreads": {"-1.5": {"hdp": -1.5, "home": {"close": 3.0}, "away": {"close": 1.5}}},
                                   "money_line": {"home": {"close": 2.0}, "away": {"close": 2.0}}}}}
        self.assertAlmostEqual(bot.nv_close_prob(c, self.tip()), 0.5)
        away = self.tip(mk="spreads", pick="Millenium Brescia", point=1.5)
        self.assertAlmostEqual(bot.nv_close_prob(c, away), 2 / 3)
        self.assertIsNone(bot.nv_close_prob(c, dict(away, point=2.5)))

    def test_full_cycle(self):
        state, env = bot.fresh_state(), {"PINNODDS_KEY": "a", "MOVIODDS_KEY": "b"}
        bot.wallets_init(state, NOW)
        FakeNv.closing, FakeNv.results, FakeNv.calls = [], [], []
        with mock.patch.object(bot, "NvApi", FakeNv), mock.patch.dict(os.environ, env):
            bot.run_pinnmovi(state, NOW)
            bot.wallets_run(state, NOW)
            self.assertEqual(len(FakeNv.calls), 2 * len(bot.NV_SPORTS))   # nyitott tipp nélkül nincs plusz hívás
            bet = state["open_bets"][0]
            self.assertEqual((bet["pick"], bet["odds"], bet["paper"]), ("Volley Vallefoglia", 2.10, True))
            self.assertTrue(state["value_list"][0]["market"].startswith("Röplabda: Italy"))
            FakeNv.closing = [{"event_id": 7, "periods": {"num_0": {"money_line": {
                "home": {"close": 1.80}, "away": {"close": 2.02}}}}}]
            FakeNv.results = [result("25-20,25-20,25-20")]
            bot.run_pinnmovi(state, LATER)
            bot.shadow_close(state, LATER)
            bot.wallets_run(state, LATER)
        done = state["settled"][0]
        self.assertEqual((done["result"], done["score"]), ("nyert", "3-0"))
        self.assertGreater(done["p_close"], 0.52)
        self.assertEqual(state["markets"]["volleyball_nv|h2h"]["live_n"], 1)
        self.assertEqual(state["shadow"]["stats"]["alap"]["n"], 1)
        self.assertGreater(state["wallets"]["alap"]["cash"], bot.START_BANK)

    def test_no_double_tip_across_sources(self):
        state = bot.fresh_state()
        state["open_bets"] = [{"event": "op_1", "sport": "volleyball_op_567", "commence": KICK, "home": "Vallefoglia",
                               "away": "Brescia", "mk": "h2h", "pick": "Brescia", "paper": True, "stake": 1}]
        evs, _ = bot.nv_events([pinn()], [movi()], "volleyball", NOW)
        cands, state["_value"] = [], []
        bot.process_events(state, "volleyball_nv", evs, NOW, cands, ["h2h", "spreads"])
        self.assertEqual((cands, state.get("shadow", {}).get("open", []), state["_value"]), ([], [], []))

    def test_not_requested_from_odds_api(self):
        self.assertTrue(bot.is_ext("soccer_nv") and bot.is_ext("soccer_op_187"))
        self.assertFalse(bot.is_ext("soccer_epl"))

    def test_quota_and_missing_keys(self):
        with mock.patch.dict(os.environ, {"PINNODDS_KEY": "", "MOVIODDS_KEY": ""}):
            state = bot.fresh_state()
            bot.run_pinnmovi(state, NOW)
            self.assertFalse(state["markets"]["handball_nv|totals"]["available"])
            state["nv"]["pinn"] = bot.NV_PINN_DAILY
            self.assertEqual(bot.NvApi(state, NOW).get("pinn", "markets"), ("keret", None))


if __name__ == "__main__":
    unittest.main()
