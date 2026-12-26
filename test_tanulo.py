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
        self.assertTrue(T.trusted(t, "nev", "fo"))
        self.assertFalse(T.trusted(t, "nev", "extra"))
        t["done"] = [{"w": "nev", "group": "fo", "result": "vesztett", "odds": 2.0, "p_close": 0.48, "profit": 0}] * 60
        self.assertFalse(T.trusted(t, "nev", "fo"))   # rossz élő CLV: nem tesz többet

    def test_regi_fajlbol_nem_tippel(self):
        state = {"notes": [], "tanulo": learned()}
        for age, tips in ((40, 0), (2, 2)):
            with mock.patch.object(T, "refit"), \
                    mock.patch.object(T, "fetch_csv", return_value=([fixture()], NOW - timedelta(hours=age))):
                T.run(state, NOW, [])
            self.assertEqual(len(state["tanulo"]["open"]), tips)


if __name__ == "__main__":
    unittest.main()
