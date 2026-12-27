"""
Felderítő, 9. kör: mennyi értékes tipp lett volna egy Altenar-oddsú irodánál (a Vegas.hu szolgáltatója
az Altenar; az ilyen irodák az OddsPapi-ban percre azonos oddsot adnak), és mennyi a bet365-nél.
Régi, lezárt meccsek teljes oddsmozgásából méri: a bot futási idejében (7, 13, 19 óra UTC) és óránkénti
figyeléssel is. A mérce mindenhol a Pinnacle azonos percben érvényes, illetve záró odds-a.
Csak összesített számokat ír ki (felderites.txt). Legfeljebb 1 hívás a havi keretből, a többi ingyenes.
"""
import gzip
import json
import os
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import bot

KEY = os.environ.get("ODDSPAPI_KEY", "").strip()
MINUTES = 200
SOFT = ("sportaza", "bet365")
WINDOWS = [("soccer", "2026-12-05", "2026-12-14", 800, 3800)]   # az első 800 a 8. körben már megvolt
OUT, LOCK, NEXT = [], threading.Lock(), [0.0]


def log(*a):
    line = " ".join(str(x) for x in a)
    if KEY:
        line = line.replace(KEY, "***")
    print(line, flush=True)
    OUT.append(line)


def history(fid):
    with LOCK:
        wait = NEXT[0] - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        NEXT[0] = time.monotonic() + 3.15
    q = urllib.parse.urlencode({"fixtureId": fid, "bookmakers": "pinnacle," + ",".join(SOFT), "apiKey": KEY})
    req = urllib.request.Request(f"{bot.OpApi.BASE}/historical-odds?{q}", headers={"Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            raw = r.read()
            return json.loads(gzip.decompress(raw) if r.headers.get("Content-Encoding") == "gzip" else raw)
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:
        return type(e).__name__


def series(h, fid, book, mid, oids, start):
    """Egy piac kimeneteinek kezdés előtti ármozgása: [[(idő, ár vagy None), ...], ...]"""
    m = bot.op_dig(bot.op_dig(h.get(fid) or h, book, "bookmakers"), mid, "markets")
    out = []
    for oid in oids:
        s = bot.op_dig(bot.op_dig(m, oid, "outcomes"), 0, "players")
        if not isinstance(s, list):
            return None
        rows = []
        for x in s:
            t, p = bot.parse_iso(str(x.get("createdAt", ""))), x.get("price")
            if t and t <= start:
                rows.append((t, p if x.get("active") is not False and isinstance(p, (int, float)) and p > 1 else None))
        if not rows:
            return None
        out.append(sorted(rows, key=lambda r: r[0]))
    return out


def at(rows, t):
    p = None
    for tt, x in rows:
        if tt > t:
            break
        p = x
    return p


def times(start, mode):
    t = (start - timedelta(hours=36)).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    while t < start - timedelta(minutes=10):
        if mode == "orankent" or t.hour in (7, 13, 19):
            yield t
        t += timedelta(hours=1)


def study(fx, kind):
    fid, start = fx["fixtureId"], bot.parse_iso(fx.get("trueStartTime") or fx["startTime"])
    sched = bot.parse_iso(fx["startTime"])
    start = min(start, sched) if start else sched
    h = history(fid)
    if not isinstance(h, dict):
        return {"err": h}
    mks = [("1X2", *bot.OP_MK[kind]["h2h"])]
    if kind == "soccer":
        mks += [(f"gól {l}", *bot.OP_MK[kind]["totals"][l]) for l in (1.5, 2.5, 3.5)]
    res = {"kind": kind, "league": f'{fx.get("categoryName")} {fx.get("tournamentName")}', "bets": [], "margin": {}, "has": set()}
    cands = []
    for name, mid, oids in mks:
        pin = series(h, fid, "pinnacle", mid, oids, start)
        if not pin:
            continue
        close = [at(r, start) for r in pin]
        if None in close:   # felfüggesztve kezdés előtt: az utolsó élő ár
            close = [next((p for _, p in reversed(r) if p), None) for r in pin]
        if None in close or not 0.98 < sum(1 / c for c in close) < 1.15:
            continue
        fc = bot.fair_probs(close)
        for book in SOFT:
            s = series(h, fid, book, mid, oids, start)
            if not s:
                continue
            res["has"].add(book)
            last = [at(r, start - timedelta(minutes=5)) for r in s]
            if None not in last and name == "1X2":
                res["margin"][book] = sum(1 / x for x in last) - 1
            for mode in ("botido", "orankent"):
                for t in times(start, mode):
                    pp = [at(r, t) for r in pin]
                    if None in pp or not 0.98 < sum(1 / c for c in pp) < 1.15:
                        continue
                    fp = bot.fair_probs(pp)
                    for i, r in enumerate(s):
                        o = at(r, t)
                        if o and bot.MIN_ODDS <= o <= bot.MAX_ODDS and 0.01 <= o * fp[i] - 1 <= bot.MAX_EDGE:
                            o30 = at(r, t + timedelta(minutes=30))
                            cands.append((book, mode, t, o * fp[i] - 1, o * fc[i] - 1, bool(o30 and o30 >= o), name))
    for th in (0.01, 0.02, 0.03, 0.05):
        first = {}
        for c in sorted(cands, key=lambda c: (c[2], -c[3])):
            if c[3] >= th:
                first.setdefault((c[0], c[1]), c)
        res["bets"] += [(th, *c) for c in first.values()]
    return res


def report(rs):
    ok = [r for r in rs if "err" not in r]
    log(f"meccs: {len(ok)} jó, hibák: {Counter(str(r['err']) for r in rs if 'err' in r).most_common(5)}")
    for scope in ["mind"]:
        part = [r for r in ok if scope in ("mind", r["kind"])]
        if not part:
            continue
        log(f"\n== {scope}: {len(part)} meccs")
        for book in SOFT:
            has = [r for r in part if book in r["has"]]
            mg = sorted(r["margin"][book] for r in part if book in r["margin"])
            log(f" {book}: {len(has)} meccsen van közös piac a Pinnacle-lel, medián árrés 1X2/győztes: "
                f"{mg[len(mg) // 2] * 100 if mg else 0:.1f}%")
            for mode in ("botido", "orankent"):
                for th in (0.01, 0.02, 0.03, 0.05):
                    b = [x for r in has for x in r["bets"] if x[0] == th and x[1] == book and x[2] == mode]
                    if len(b) < 2:
                        log(f"   {mode:8} előny>={th:.0%}: {len(b)} tipp")
                        continue
                    clv = [x[5] for x in b]
                    m = sum(clv) / len(clv)
                    se = (sum((c - m) ** 2 for c in clv) / (len(clv) - 1) / len(clv)) ** 0.5
                    log(f"   {mode:8} előny>={th:.0%}: {len(b):4} tipp ({len(b) / max(1, len(has)) * 100:.1f}/100 meccs) "
                        f"CLV {m * 100:+.2f}% (±{se * 100:.2f}), medián {sorted(clv)[len(clv) // 2] * 100:+.2f}%, pozitív {sum(c > 0 for c in clv) / len(clv):.0%}, "
                        f"30 perc múlva is megvolt {sum(x[6] for x in b) / len(b):.0%}")
    # az Altenar-tippek egyenként (csak számok): (előny, CLV, 30 perc múlva is megvolt), a 8. körrel való összevonáshoz
    for mode in ("botido", "orankent"):
        b = [x for r in ok for x in r["bets"] if x[0] == 0.02 and x[1] == "sportaza" and x[2] == mode]
        log(f"\nAltenar {mode} 2%+:", [(round(x[4] * 100, 1), round(x[5] * 100, 1), int(x[6])) for x in b])
        for k in (0, 1):
            c = [x[5] for x in b if x[6] == bool(k)]
            log("  30 perc múlva", "is megvolt:" if k else "már nem:", len(c), "tipp, CLV", round(sum(c) / max(1, len(c)) * 100, 2))
    top = Counter()
    n = Counter(r["league"] for r in ok)
    for r in ok:
        for x in r["bets"]:
            if x[0] == 0.03 and x[1] == "sportaza" and x[2] == "orankent":
                top[r["league"]] += 1
    log("\nAltenar, óránként, 3%+, bajnokságonként (tipp/meccs):", [(k, v, n[k]) for k, v in top.most_common(20)])


def main():
    log("OddsPapi felderítés, 9. kör", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    if not KEY:
        return log("HIBA: nincs ODDSPAPI_KEY titok beállítva a GitHubon.")
    opi, jobs = bot.OpApi(KEY, {}, 1), []
    for kind, a, b, skip, n in WINDOWS:
        st, fx = opi.get("/fixtures", sportId=bot.OP_SPORT_ID[kind], statusId=2,
                         **{"from": a + "T00:00:00Z", "to": b + "T00:00:00Z"})
        if st != 200 or not isinstance(fx, list):
            log("fixtures", kind, st, str(fx)[:200])
            break   # ne fogyjon hiába a keret
        withp = [f for f in fx if (f.get("externalProviders") or {}).get("pinnacleId")] or fx
        log("fixtures", kind, a, len(fx), "meccs, Pinnacle-azonosítóval:", len(withp))
        random.Random(1).shuffle(withp)
        jobs.append([(f, kind) for f in withp[skip:n]])
    # váltott sorrend, hogy idő előtti leállásnál is minden sportból legyen minta
    order = [x for i in range(max(map(len, jobs), default=0)) for j in jobs for x in j[i:i + 1]]
    end, rs = time.monotonic() + MINUTES * 60, []

    def one(a):
        if time.monotonic() > end:
            return None
        try:
            return study(*a)
        except Exception as e:
            return {"err": f"{type(e).__name__} {e}"[:80]}
    with ThreadPoolExecutor(3) as ex:
        for i, r in enumerate(ex.map(one, order)):
            if r:
                rs.append(r)
            if i % 50 == 49:
                print(i + 1, "kész", flush=True)
    report(rs)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        log("HIBA:", traceback.format_exc())
    finally:
        with open("felderites.txt", "w", encoding="utf-8") as f:
            f.write("\n".join(OUT) + "\n")
