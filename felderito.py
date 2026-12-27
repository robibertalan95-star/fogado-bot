"""
Felderítő, 11. kör: MELYIK SPORTÁGBAN van valódi előny? Lezárt meccsek teljes oddsmozgásából méri, hogy
a bet365 és az Altenar-oddsú irodák (a Vegas.hu szolgáltatója az Altenar) mennyi értékes tippet adtak
a Pinnacle-höz képest. Piacok: győztes/1X2, összpont/gól, hendikep (csak fél vonalak), teljes meccs.
Csak összesített számokat ír ki (felderites.txt). Legfeljebb 10 hívás a havi keretből, a többi ingyenes.
"""
import gzip
import json
import os
import random
import subprocess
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
MINUTES = 95
SOFT = ("sportaza", "bet365")
SPORTS = {"badminton": (49, 250), "futsal": (29, 200), "snooker": (24, 200), "mma": (20, 200), "cricket": (27, 150),
          "baseball": (13, 150), "valorant": (61, 200), "floorball": (33, 150), "waterpolo": (28, 100)}
START = "2026-12-27T10:54:00Z"   # a 10. kör után indul, hogy ne zavarják egymást (3 mp-es hívásszünet)
A, B = "2026-12-14", "2026-12-23"
MARKETS = {}   # sportId -> [(típus, marketId, [kimenetek], vonal)]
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
    avail = bot.op_dig(h.get(fid) or h, "pinnacle", "bookmakers") or {}
    avail = avail.get("markets") or avail
    mks = [m for m in MARKETS.get(SPORTS[kind][0], []) if str(m[1]) in avail]
    res = {"kind": kind, "league": f'{fx.get("categoryName")} {fx.get("tournamentName")}', "bets": [], "margin": {}, "has": set(), "pin": set()}
    cands = []
    for name, mid, oids, _ in mks:
        pin = series(h, fid, "pinnacle", mid, oids, start)
        if not pin:
            continue
        close = [at(r, start) for r in pin]
        if None in close:   # felfüggesztve kezdés előtt: az utolsó élő ár
            close = [next((p for _, p in reversed(r) if p), None) for r in pin]
        if None in close or not 0.98 < sum(1 / c for c in close) < 1.15:
            continue
        fc = bot.fair_probs(close)
        res["pin"].add(name)
        for book in SOFT:
            s = series(h, fid, book, mid, oids, start)
            if not s:
                continue
            res["has"].add(book)
            last = [at(r, start - timedelta(minutes=5)) for r in s]
            if None not in last and name == "győztes":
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


def line(label, b, n):
    if len(b) < 2:
        return log(f"   {label}: {len(b)} tipp")
    clv = [max(-0.3, min(0.3, x[5])) for x in b]   # a kiugró (hibagyanús) értékek ±30%-ra vágva
    m = sum(clv) / len(clv)
    se = (sum((c - m) ** 2 for c in clv) / (len(clv) - 1) / len(clv)) ** 0.5
    log(f"   {label}: {len(b):4} tipp ({len(b) / max(1, n) * 100:.1f}/100 meccs) CLV {m * 100:+.2f}% (±{se * 100:.2f}), "
        f"medián {sorted(clv)[len(clv) // 2] * 100:+.2f}%, pozitív {sum(c > 0 for c in clv) / len(clv):.0%}, "
        f"30 perc múlva is megvolt {sum(x[6] for x in b) / len(b):.0%}")


def report(rs):
    ok = [r for r in rs if "err" not in r]
    log(f"meccs: {len(ok)} jó, hibák: {Counter(str(r['err']) for r in rs if 'err' in r).most_common(5)}")
    for scope in ["mind", *SPORTS]:
        part = [r for r in ok if scope in ("mind", r["kind"])]
        if not part:
            continue
        log(f"\n== {scope}: {len(part)} meccs, Pinnacle-piac van: {sum(bool(r['pin']) for r in part)}")
        for book in SOFT:
            has = [r for r in part if book in r["has"]]
            mg = sorted(r["margin"][book] for r in part if book in r["margin"])
            log(f" {book}: {len(has)} közös meccs, medián árrés a győztes-piacon: {mg[len(mg) // 2] * 100 if mg else 0:.1f}%")
            for mode in ("botido", "orankent"):
                for th in (0.02, 0.03, 0.05):
                    line(f"{mode:8} {th:.0%}+", [x for r in has for x in r["bets"] if x[0] == th and x[1] == book and x[2] == mode], len(has))
            b = [x for r in has for x in r["bets"] if x[0] == 0.02 and x[1] == book and x[2] == "botido"]
            for t in ("győztes", "összpont", "hendikep"):
                line(f"  ebből {t}", [x for x in b if x[7] == t], len(has))
        lg = {}
        for r in part:
            for x in r["bets"]:
                if x[0] == 0.02 and x[1] == "bet365" and x[2] == "botido":
                    lg.setdefault(r["league"], []).append(x[5])
        if scope != "mind":
            n = Counter(r["league"] for r in part)
            log(" bet365 ligák (tipp, meccs, átlag CLV%):", [(k, len(v), n[k], round(sum(v) / len(v) * 100, 1))
                                                        for k, v in sorted(lg.items(), key=lambda a: -len(a[1]))[:10]])


def load_markets(opi):
    st, mk = opi.get("/markets")
    if st != 200:
        return log("markets", st, str(mk)[:200])
    ids = {v[0] for v in SPORTS.values()}
    names = {"moneyline": "győztes", "1x2": "győztes", "totals": "összpont", "spreads": "hendikep"}
    for m in mk:
        t, h = m.get("marketType"), float(m.get("handicap") or 0)
        if m.get("sportId") not in ids or m.get("playerProp") or t not in names or m.get("period") not in ("fulltime", "result"):
            continue
        if t in ("totals", "spreads") and abs(h * 2 % 2 - 1) > 1e-9:
            continue   # csak fél vonal: nincs visszajáró tét
        MARKETS.setdefault(m["sportId"], []).append((names[t], m["marketId"], [o["outcomeId"] for o in m["outcomes"]], h))
    log("piacok sportonként:", {k: len(v) for k, v in MARKETS.items()})


def main():
    log("OddsPapi felderítés, 11. kör", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    if not KEY:
        return log("HIBA: nincs ODDSPAPI_KEY titok beállítva a GitHubon.")
    wait = (bot.parse_iso(START) - datetime.now(timezone.utc)).total_seconds()
    if wait > 0:
        time.sleep(wait)
        subprocess.run(["git", "pull", "-q", "--rebase"], check=False)
    opi, jobs = bot.OpApi(KEY, {}, 10), []
    load_markets(opi)
    for kind, (sid, n) in SPORTS.items():
        st, fx = opi.get("/fixtures", sportId=sid, statusId=2, **{"from": A + "T00:00:00Z", "to": B + "T00:00:00Z"})
        if st != 200 or not isinstance(fx, list):
            log("fixtures", kind, st, str(fx)[:160])
            continue
        withp = [f for f in fx if (f.get("externalProviders") or {}).get("pinnacleId")]
        log("fixtures", kind, len(fx), "meccs, Pinnacle-azonosítóval:", len(withp))
        random.Random(1).shuffle(withp)
        if withp:
            jobs.append([(f, kind) for f in withp[:n]])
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
