"""Hálózat nélküli tesztek a tanuló modulhoz:  python3 -m unittest"""
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import bot
import tanulo as T

NOW = datetime(2026, 12, 24, 15, 0, tzinfo=timezone.utc)


def fixture(**kw):
    r = {"Div": "E0", "Date": "26/12/2026", "Time": "15:00", "HomeTeam": "A", "AwayTeam": "B",
         "BFEH": "2.00", "BFED": "3.70", "BFEA": "4.40", "AvgH": "1.95", "AvgD": "3.60", "AvgA": "4.10",
         "MaxH": "2.12", "MaxD": "3.55", "MaxA": "4.05", "B365H": "2.10", "B365D": "3.50", "B365A": "4.00"}
    r.update(kw)
    return r


def learned():
    t = T.fresh()
    test = {"n": 400, "clv": 0.015}
    t["model"] = {"day": "x", "w": [-0.01, 0.009, 0.4, 0.45, 0.24, 0.02, 0, -0.06, 0.02],
                  "test": {"nev": test, "max": test}}
    return t


class Tanulo(unittest.TestCase):
    def test_devig(self):
        self.assertAlmostEqual(sum(T.devig([2.0, 3.6, 4.2])), 1)
        self.assertIsNone(T.devig([1.01, 1.02, 1.05], 0.985, 1.05))   # illikvid tőzsdei piac
        self.assertIsNone(T.devig([2.0, None, 4.2]))

    def test_solve(self):
        x = T.solve([[0, 2, 1], [1, 1, 0], [3, 0, 1]], [7, 3, 6])
        for a, b in zip(x, (1, 2, 3)):
            self.assertAlmostEqual(a, b)

    def test_kickoff_brit_ido(self):
        self.assertEqual(T.kickoff("26/12/2026", "15:00").hour, 15)
        self.assertEqual(T.kickoff("26/06/2026", "15:00").hour, 14)   # nyári időszámítás
        self.assertIsNone(T.kickoff("26/12/2026", ""))

    def test_tipp_es_elszamolas(self):
        t = learned()
        n, _ = T.scan(t, [fixture()], "fo", NOW, [])
        self.assertEqual(n, 2)
        b = next(x for x in t["open"] if x["w"] == "nev")
        self.assertEqual((b["book"], b["odds"], b["i"]), ("bet365", 2.10, 0))
        self.assertTrue(0 < b["stake"] <= 500 and 1.9 < b["min_odds"] <= 2.10)
        self.assertEqual(T.scan(t, [fixture()], "fo", NOW, [])[0], 0)   # nincs dupla tipp
        res = fixture(FTHG="2", FTAG="1", AvgCH="1.85", AvgCD="3.7", AvgCA="4.6")
        with mock.patch.object(bot, "fd_download", return_value=[res]):
            self.assertEqual(T.settle(t, NOW + timedelta(days=4)), 2)
        self.assertEqual(t["open"], [])
        self.assertAlmostEqual(T.bank(t, "nev"), 50000 + b["stake"] * 1.10, places=1)
        self.assertGreater(b["odds"] * b["p_close"], 1)
        T.publish(t)
        self.assertEqual(t["summary"][0]["wins"], 1)

    def test_nincs_tipp(self):
        self.assertEqual(T.scan(learned(), [fixture()], "fo", NOW + timedelta(days=5), [])[0], 0)   # elkezdődött
        self.assertEqual(T.scan(learned(), [fixture(MaxH="1.95", B365H="1.90")], "fo", NOW, [])[0], 0)
        self.assertEqual(T.scan(learned(), [fixture(MaxH="3.5", B365H="1.90")], "fo", NOW, [])[0], 0)   # hibás odds

    def test_pinnacle_elmozdult(self):
        ev = {"kind": "soccer", "start": T.kickoff("26/12/2026", "15:00"), "home": "A", "away": "B",
              "h2h": {"home": 0.44, "draw": 0.28, "away": 0.28}, "tot": {}}
        n, stale = T.scan(learned(), [fixture()], "fo", NOW, [ev])
        self.assertEqual((n, stale), (0, 2))

    def test_fek(self):
        t = learned()
        self.assertEqual(T.trust(t, "nev", "fo"), 1.0)
        self.assertEqual(T.trust(t, "nev", "extra"), 0)
        def done(clv, n, group="fo"):
            return [{"w": "nev", "group": group, "result": "vesztett", "odds": 2.0, "pred": 0.01,
                     "p_close": (1 + clv) / 2, "profit": 0,
                     "div": "E1", "home": "C", "away": "D", "date": "2026-12-01"}] * n
        t["done"] = done(0.01, 60)
        self.assertEqual(T.trust(t, "nev", "fo"), 1.0)
        t["done"] = done(0.05, 60)
        self.assertEqual(T.trust(t, "nev", "fo"), 1.0)          # sosem emel az alap fölé
        t["done"] = done(0.0, 50)
        self.assertAlmostEqual(T.trust(t, "nev", "fo"), 0.5)    # nincs élő előny: fele tét
        t["done"] = done(-0.04, 60)
        self.assertEqual(T.trust(t, "nev", "fo"), 0)            # rossz élő CLV: nem tesz többet
        T.scan(t, [fixture()], "fo", NOW, [])
        self.assertEqual([b["stake"] for b in t["open"] if b["w"] == "nev"], [0])   # de mér tovább
        t["done"] = done(0.01, 49, "extra")
        self.assertEqual(T.trust(t, "nev", "extra"), 0)
        t["done"] = done(0.01, 50, "extra")
        self.assertEqual(T.trust(t, "nev", "extra"), 1.0)

    def test_max_3_odds(self):
        r = fixture(MaxH="1.95", B365H="1.90", MaxD="3.95", B365D="3.95")
        self.assertTrue([o for o in T.match_options(r) if o[3] == 3.95])   # tanulni tanul belőle
        self.assertEqual(T.scan(learned(), [r], "fo", NOW, [])[0], 0)

    def test_nyitott_plafon(self):
        t = learned()
        rows = [fixture(HomeTeam=f"H{i}", AwayTeam=f"V{i}") for i in range(60)]
        T.scan(t, rows, "fo", NOW, [])
        stakes = [b["stake"] for b in t["open"] if b["w"] == "nev"]
        self.assertEqual(len(stakes), 60)
        self.assertTrue(4900 < sum(stakes) <= 5000 and max(stakes) - min(stakes) <= 1)
        T.scan(t, [fixture(HomeTeam="X", AwayTeam="Y")], "fo", NOW, [])
        self.assertLessEqual(sum(b["stake"] for b in t["open"] if b["w"] == "nev"), 5000)

    def test_szezonok(self):
        self.assertEqual(T.seasons(datetime(2026, 12, 1)), ["2425", "2526", "2627"])
        self.assertEqual(T.seasons(datetime(2027, 6, 30))[-1], "2627")
        self.assertEqual(T.seasons(datetime(2027, 7, 1))[-1], "2728")

    def test_alaptudas(self):
        p = T.load_prior()
        self.assertGreater(p["rows"], 50000)
        w = T.Ridge(p).fit()
        self.assertTrue(0.1 < w[2] < 1 and 0.05 < w[3] < 1)   # mindkét forrás előnye pozitív súlyú
        with mock.patch.object(T, "PRIOR_FILE", "/nincs/ilyen"):
            self.assertIsNone(T.load_prior())

    def test_regi_fajlbol_nem_tippel(self):
        state = {"notes": [], "tanulo": learned()}
        for age, tips in ((40, 0), (2, 2)):
            with mock.patch.object(T, "refit"), \
                    mock.patch.object(T, "fetch_csv", return_value=([fixture()], NOW - timedelta(hours=age))):
                T.run(state, NOW, [])
            self.assertEqual(len(state["tanulo"]["open"]), tips)


if __name__ == "__main__":
    unittest.main()
