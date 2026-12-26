"""
Tanuló modul: több iroda és a Betfair tőzsde ingyenes oddsaiból (football-data.co.uk) keres értéket,
és minden nap újratanul a legfrissebb meccsekből. Nem használ API-kreditet, csak alapkönyvtárat.

HOGYAN DÖNT
  1. Meccsenként két független valós esélyt számol: a Betfair tőzsdéből és a piaci átlagból.
  2. Egy regresszió a múltbeli meccseken megtanulta, hogy ezekből mennyi ZÁRÓODDS-ELŐNY (CLV) várható.
     Azért a CLV-t tanulja és nem a nyert/vesztettet, mert abban sokkal kisebb a szerencse szerepe.
  3. Akkor tippel, ha a várható CLV legalább MIN_PRED.
  4. A záró oddsokat és az eredményeket visszatölti, és azokból is tanul.

ÓVINTÉZKEDÉSEK (mindegyiket a múltbeli adatok indokolják)
  - Az illikvid tőzsdei árakat (irreális árrés) eldobja: ezek hamis "értéket" mutatnak.
  - Csak frissen közzétett oddsfájlból tippel: a fájl hetente csak párszor frissül.
  - Ha a PinnFeed szerint a Pinnacle már elmozdult az odds mellől, a tippet kihagyja.
  - Tét csak akkor van, ha az előreléptetett (soha nem látott hónapokon mért) CLV pozitív,
    és az élő eredmények sem cáfolják. Különben csak mér.

Önálló használat:  python3 tanulo.py --teszt   (múltbeli ellenőrzés, semmit nem ír)
"""
import csv
import io
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import bot

SEASONS = ["2425", "2526", "2627"]   # Betfair-odds csak a 2024/25-ös szezontól van
LEAGUES = {
    "E0": "Premier League", "E1": "Championship", "E2": "League One", "E3": "League Two",
    "EC": "National League", "SC0": "Skót Premiership", "SC1": "Skót Championship",
    "SC2": "Skót League One", "SC3": "Skót League Two", "D1": "Bundesliga", "D2": "2. Bundesliga",
    "I1": "Serie A", "I2": "Serie B", "SP1": "La Liga", "SP2": "La Liga 2", "F1": "Ligue 1",
    "F2": "Ligue 2", "N1": "Eredivisie", "B1": "Belga liga", "P1": "Portugál liga",
    "T1": "Török Süper Lig", "G1": "Görög Super League",
}
EXTRA = {   # ezekhez nincs nyitó-odds múlt: téttel csak élő bizonyítás után fogad rájuk
    "Argentina": "ARG", "Austria": "AUT", "Brazil": "BRA", "China": "CHN", "Denmark": "DNK",
    "Finland": "FIN", "Ireland": "IRL", "Japan": "JPN", "Mexico": "MEX", "Norway": "NOR",
    "Poland": "POL", "Romania": "ROU", "Russia": "RUS", "Sweden": "SWE", "Switzerland": "SWZ", "USA": "USA",
}
BASE = "https://www.football-data.co.uk/"
BOOKS = {"B365": "bet365", "BFD": "Betfair Sportsbook", "BV": "BetVictor", "BW": "bwin",
         "PP": "Paddy Power", "SKB": "Sky Bet", "WH": "William Hill", "LB": "Ladbrokes", "CL": "Coral"}
MIN_PRED = 0.0025         # ennyi várható CLV-től tippel
MIN_ODDS, MAX_ODDS = 1.30, 5.00
MAX_RAW_EDGE = 0.12       # ennél nagyobb nyers előny: valószínűleg hibás odds
TRAIN_EDGE = -0.03        # a tanuláshoz a nem értékes, de közeli oddsok is kellenek
RIDGE = 20.0
WARMUP = 4                # az előreléptetett méréshez ennyi hónap tanulás kell
MIN_TRAIN = 5000          # ennél kevesebb tanulósornál megtartja az előző modellt
FRESH_HOURS = 15          # ennél régebben közzétett oddsfájlból nem tippel
PIN_TOL = -0.02           # a Pinnacle szerint ennél rosszabb oddsot kihagyja
KELLY, MAX_STAKE, MAX_OPEN = 0.25, 0.01, 0.20
LIVE_CHECK = 50           # ennyi élő mérés után számít az élő CLV is
VOID_DAYS = 14
KEEP_DONE = 1500
WALLETS = {"nev": "Megnevezett irodák (tényleg megfogható odds)", "max": "Piaci legjobb odds (elméleti)"}
LONDON = ZoneInfo("Europe/London")


# ---------- esélyek ----------
def devig(odds, lo=None, hi=None):
    """Árrés nélküli esélyek hatvány-módszerrel (a nagy esélytelenek túlárazását is kezeli)."""
    if any(o is None or o <= 1 for o in odds):
        return None
    q = [1 / o for o in odds]
    s = sum(q)
    if not ((lo or 0.98) <= s <= (hi or 1.15)):
        return None
    a, b = 0.5, 2.5
    for _ in range(30):
        k = (a + b) / 2
        if sum(x ** k for x in q) > 1:
            a = k
        else:
            b = k
    p = [x ** k for x in q]
    t = sum(p)
    return [x / t for x in p]


def cols(prefix, mk, close=False):
    c = prefix + ("C" if close else "")
    return [c + x for x in (("H", "D", "A") if mk == "h2h" else (">2.5", "<2.5"))]


def odds(row, prefix, mk, close=False):
    return [bot.to_float(row.get(c)) for c in cols(prefix, mk, close)]


def refs(row, mk, close=False):
    """(tőzsdei esélyek vagy None, piaci átlag esélyei vagy None)"""
    return devig(odds(row, "BFE", mk, close), 0.985, 1.05), devig(odds(row, "Avg", mk, close))


def closing(row, mk):
    b, a = refs(row, mk, True)
    if a and b:
        return [(x + y) / 2 for x, y in zip(a, b)]
    return a or b


def best_named(row, mk):
    """Kimenetenként a legjobb odds a megnevezett irodáknál: [(odds, iroda)]"""
    out = [(0, "")] * (3 if mk == "h2h" else 2)
    for pre, name in BOOKS.items():
        for i, o in enumerate(odds(row, pre, mk)):
            if o and o > out[i][0]:
                out[i] = (o, name)
    return out


def features(mk, i, price, bfe, avg):
    """(jellemzők, nyers előny az átlaghoz) vagy None, ha az odds kívül esik a tanult tartományon."""
    if not price or not MIN_ODDS <= price <= MAX_ODDS:
        return None
    ea = price * avg[i] - 1
    eb = price * bfe[i] - 1 if bfe else None
    if not TRAIN_EDGE < ea < MAX_RAW_EDGE or (eb is not None and eb >= MAX_RAW_EDGE):
        return None
    b = max(-0.08, eb) if eb is not None else 0.0
    ou = 1.0 if mk == "totals" else 0.0
    return [1.0, 1.0 if bfe else 0.0, b, ea, min(b, ea), avg[i] - 0.4, ou, ou * ea,
            1.0 if mk == "h2h" and i == 1 else 0.0]


PENALTY = [1e-6, 1.0, 0.001, 0.001, 0.001, 0.05, 1.0, 0.001, 1.0]


# ---------- tanulás ----------
def solve(a, y):
    """Lineáris egyenletrendszer (Gauss-elimináció főelem-kiválasztással)."""
    n = len(y)
    m = [row[:] + [y[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[p] = m[p], m[c]
        for r in range(c + 1, n):
            f = m[r][c] / m[c][c]
            for k in range(c, n + 1):
                m[r][k] -= f * m[c][k]
    w = [0.0] * n
    for r in range(n - 1, -1, -1):
        w[r] = (m[r][n] - sum(m[r][k] * w[k] for k in range(r + 1, n))) / m[r][r]
    return w


class Ridge:
    def __init__(self):
        n = len(PENALTY)
        self.a = [[RIDGE * PENALTY[i] if i == j else 0.0 for j in range(n)] for i in range(n)]
        self.y = [0.0] * n
        self.n = 0

    def add(self, x, y):
        self.n += 1
        for i, xi in enumerate(x):
            if xi:
                self.y[i] += xi * y
                row = self.a[i]
                for j, xj in enumerate(x):
                    row[j] += xi * xj

    def fit(self):
        return solve(self.a, self.y)


def predict(w, x):
    return sum(a * b for a, b in zip(w, x))


def won(mk, i, hg, ag):
    if mk == "h2h":
        return i == (0 if hg > ag else 1 if hg == ag else 2)
    return i == (0 if hg + ag > 2.5 else 1)


def match_options(row):
    """Egy meccs minden vizsgálható kimenete: (piac, kimenet, tárca, odds, iroda, jellemzők)."""
    out = []
    for mk in ("h2h", "totals"):
        bfe, avg = refs(row, mk)
        if not avg:
            continue
        named, mx = best_named(row, mk), odds(row, "Max", mk)
        for i in range(len(avg)):
            for wid, price, book in (("max", mx[i], "piaci maximum"), ("nev", named[i][0], named[i][1])):
                x = features(mk, i, price, bfe, avg)
                if x:
                    if wid == "max" and named[i][0] >= price - 1e-9:
                        book = named[i][1]
                    out.append((mk, i, wid, price, book, x))
    return out


def train(rows):
    """rows: [(dátum, sor)]. Hónapról hónapra halad: minden hónapot csak a korábbiakból tanult
    modellel értékel (így a mérés nem lát előre). Vissza: (súlyok, tanulósorok, mérések)."""
    months = {}
    for d, r in rows:
        months.setdefault((d.year, d.month), []).append(r)
    model, bets = Ridge(), {w: [] for w in WALLETS}
    for idx, ym in enumerate(sorted(months)):
        w = model.fit() if idx >= WARMUP and model.n else None
        fresh = []
        for r in months[ym]:
            hg, ag = int(bot.to_float(r["FTHG"])), int(bot.to_float(r["FTAG"]))
            close = {mk: closing(r, mk) for mk in ("h2h", "totals")}
            top = {}
            for mk, i, wid, price, book, x in match_options(r):
                if not close[mk]:
                    continue
                clv = price * close[mk][i] - 1
                if wid == "max":
                    fresh.append((x, clv))
                if w:
                    p = predict(w, x)
                    if p >= MIN_PRED and p > top.get(wid, (0,))[0]:
                        top[wid] = (p, clv, price - 1 if won(mk, i, hg, ag) else -1.0, ym)
            for wid, t in top.items():
                bets[wid].append(t)
        for x, clv in fresh:
            model.add(x, clv)
    return model.fit() if model.n else None, model.n, bets


def summary(bets):
    n = len(bets)
    if not n:
        return {"n": 0, "clv": None, "roi": None, "roi_se": None, "pred": None}
    roi = sum(b[2] for b in bets) / n
    var = sum((b[2] - roi) ** 2 for b in bets) / n
    return {"n": n, "clv": round(sum(b[1] for b in bets) / n, 4), "roi": round(roi, 4),
            "roi_se": round((var / n) ** 0.5, 4), "pred": round(sum(b[0] for b in bets) / n, 4)}


# ---------- adatok ----------
def load_rows(seasons):
    out = []
    with ThreadPoolExecutor(4) as ex:   # előre, párhuzamosan letölti a fájlokat
        list(ex.map(lambda a: bot.fd_download(*a), [(c, s) for c in LEAGUES for s in seasons]))
    for code in LEAGUES:
        for season in seasons:
            for r in bot.fd_download(code, season):
                d = bot.parse_date(r.get("Date") or "")
                if d and r.get("HomeTeam") and bot.to_float(r.get("FTHG")) is not None \
                        and bot.to_float(r.get("FTAG")) is not None:
                    out.append((d, r))
    return out


def fetch_csv(path):
    """(sorok, közzététel ideje)"""
    with urllib.request.urlopen(BASE + path, timeout=40) as r:
        stamp = r.headers.get("Last-Modified")
        text = r.read().decode("utf-8-sig", errors="ignore")
    return list(csv.DictReader(io.StringIO(text))), parsedate_to_datetime(stamp) if stamp else None


def kickoff(date, time):
    """A fájlok brit idő szerintiek."""
    d = bot.parse_date(date or "")
    try:
        h, m = (time or "").split(":")[:2]
        return d.replace(hour=int(h), minute=int(m), tzinfo=LONDON).astimezone(timezone.utc)
    except (AttributeError, ValueError):
        return None


# ---------- élő működés ----------
def fresh():
    return {"model": None, "open": [], "done": [], "seen": {}, "live": {}}


def bank(t, wid):
    return bot.START_BANK + sum(b["profit"] for b in t["done"] if b["w"] == wid) + t.get("old", {}).get(wid, 0.0)


def live_stats(t):
    out = {}
    for b in t["done"]:
        s = out.setdefault((b["w"], b["group"]), {"n": 0, "wins": 0, "clv_n": 0, "clv": 0.0, "flat": 0.0})
        if b["result"] == "érvénytelen":
            continue
        s["n"] += 1
        s["wins"] += b["result"] == "nyert"
        s["flat"] += b["odds"] - 1 if b["result"] == "nyert" else -1
        if b.get("p_close"):
            s["clv_n"] += 1
            s["clv"] += b["odds"] * b["p_close"] - 1
    return out


def trusted(t, wid, group):
    """Mehet-e tét? A fő ligáknál a múltbeli mérés dönt, amit az élő eredmény felülírhat;
    az extra ligáknál csak az élő mérés."""
    s = live_stats(t).get((wid, group))
    if s and s["clv_n"] >= LIVE_CHECK:
        return s["clv"] > 0
    past = ((t.get("model") or {}).get("test") or {}).get(wid) or {}
    return group == "fo" and past.get("n", 0) >= 200 and (past.get("clv") or 0) > 0


def settle(t, now):
    """Eredmény és záró odds ugyanabból a forrásból, ezért a csapatnevek pontosan egyeznek."""
    due = [b for b in t["open"] if bot.parse_iso(b["commence"]) < now - timedelta(hours=3)]
    if not due:
        return 0
    index = {}
    for div in {b["div"] for b in due if b["group"] == "fo"}:
        for season in SEASONS[-2:]:
            for r in bot.fd_download(div, season):
                index[(div, r.get("HomeTeam"), r.get("AwayTeam"), bot.parse_date(r.get("Date") or ""))] = \
                    (r, r.get("FTHG"), r.get("FTAG"))
    for country in {b["div"] for b in due if b["group"] == "extra"}:
        try:
            for r in fetch_csv(f"new/{EXTRA[country]}.csv")[0]:
                index[(country, r.get("Home"), r.get("Away"), bot.parse_date(r.get("Date") or ""))] = \
                    (r, r.get("HG"), r.get("AG"))
        except Exception as e:
            print(f"  ! {country} eredmények: {e}")
    n, still = 0, []
    for b in t["open"]:
        kick = bot.parse_iso(b["commence"])
        hit = None
        if b in due:
            day = datetime.strptime(b["date"], "%Y-%m-%d")
            for off in (0, 1, -1, 2, 3):   # elhalasztott meccs: pár nap csúszás még ugyanaz
                hit = index.get((b["div"], b["home"], b["away"], day + timedelta(days=off)))
                if hit:
                    break
        hg, ag = (bot.to_float(hit[1]), bot.to_float(hit[2])) if hit else (None, None)
        if hg is None or ag is None:
            if now - kick > timedelta(days=VOID_DAYS):
                b.update(result="érvénytelen", profit=0.0, score="-")
                t["done"].append(b)
            else:
                still.append(b)
            continue
        ok = won(b["mk"], b["i"], int(hg), int(ag))
        close = closing(hit[0], b["mk"])
        b.update(result="nyert" if ok else "vesztett", score=f"{int(hg)}-{int(ag)}",
                 profit=round(b["stake"] * (b["odds"] - 1) if ok else -b["stake"], 2),
                 p_close=round(close[b["i"]], 4) if close else None)
        t["done"].append(b)
        n += 1
    t["open"] = still
    drop = t["done"][:-KEEP_DONE]
    for b in drop:   # a régi tippek törlődnek, de a pénzük megmarad az egyenlegben
        old = t.setdefault("old", {})
        old[b["w"]] = round(old.get(b["w"], 0.0) + b["profit"], 2)
    t["done"] = t["done"][-KEEP_DONE:]
    return n


def refit(t, now):
    day = now.strftime("%Y-%m-%d")
    if (t.get("model") or {}).get("day") == day:
        return
    rows = load_rows(SEASONS)
    w, n, bets = train(rows)
    if not w or n < MIN_TRAIN:
        raise RuntimeError(f"kevés tanulóadat ({n} sor), az előző modell marad")
    t["model"] = {"day": day, "w": [round(x, 6) for x in w], "rows": n, "matches": len(rows),
                  "test": {k: summary(v) for k, v in bets.items()}}


def scan(t, rows, group, now, pin):
    """Tippek egy frissen közzétett oddsfájlból; tárcánként és meccsenként legfeljebb egy."""
    w, have = t["model"]["w"], {(b["w"], b["div"], b["home"], b["away"], b["date"]) for b in t["open"] + t["done"][-300:]}
    found, stale = [], 0
    for r in rows:
        if group == "extra":
            r = dict(r, HomeTeam=r.get("Home"), AwayTeam=r.get("Away"), Div=r.get("Country"))
        div, home, away = r.get("Div"), r.get("HomeTeam"), r.get("AwayTeam")
        kick = kickoff(r.get("Date"), r.get("Time"))
        if not kick or kick <= now or not home or div not in (LEAGUES if group == "fo" else EXTRA):
            continue
        ev = bot.pf_find(pin, "soccer_", home, away, kick) if pin else None
        top = {}
        for mk, i, wid, price, book, x in match_options(r):
            p = predict(w, x)
            if p < MIN_PRED or p <= top.get(wid, (0,))[0]:
                continue
            side = (home, "Draw", away)[i] if mk == "h2h" else ("Over", "Under")[i]
            point = 2.5 if mk == "totals" else None
            pp = bot.pf_prob(ev, mk, side, point, home, away) if ev else None
            if pp and price * pp - 1 < PIN_TOL:
                stale += 1
                continue
            top[wid] = (p, mk, i, side, point, price, book, pp)
        date = bot.parse_date(r["Date"]).strftime("%Y-%m-%d")
        for wid, (p, mk, i, side, point, price, book, pp) in top.items():
            if (wid, div, home, away, date) in have:
                continue
            fair = price / (1 + p)
            found.append({"w": wid, "group": group, "div": div,
                          "league": LEAGUES.get(div) or f"{div} – {r.get('League')}", "date": date,
                          "commence": kick.strftime("%Y-%m-%dT%H:%MZ"), "home": home, "away": away, "mk": mk, "i": i,
                          "tip": bot.tip_label("soccer_", mk, side, point, home, away),
                          "odds": round(price, 2), "min_odds": round(fair * (1 + MIN_PRED), 2), "book": book,
                          "pred": round(p, 4), "pin": round(1 / pp, 2) if pp else None})
    for wid in WALLETS:
        cash, go = bank(t, wid), trusted(t, wid, group)
        used = sum(b["stake"] for b in t["open"] if b["w"] == wid)
        for b in sorted((b for b in found if b["w"] == wid), key=lambda b: -b["pred"]):
            stake = round(cash * min(MAX_STAKE, KELLY * b["pred"] / (b["odds"] - 1))) if go else 0
            b["stake"] = max(0, min(stake, int(cash * MAX_OPEN - used)))
            used += b["stake"]
            t["open"].append(b)
    return len(found), stale


def publish(t):
    """Összesítés a weboldalnak és a heti jelentésnek."""
    rows, st = [], live_stats(t)
    for wid, name in WALLETS.items():
        parts = [s for (w, _), s in st.items() if w == wid]
        tot = {k: sum(s[k] for s in parts) for k in ("n", "wins", "clv_n", "clv", "flat")} if parts else \
            {"n": 0, "wins": 0, "clv_n": 0, "clv": 0.0, "flat": 0.0}
        eq = round(bank(t, wid), 2)
        rows.append({"id": wid, "name": name, "equity": eq, "profit": round(eq - bot.START_BANK, 2), "n": tot["n"],
                     "wins": tot["wins"], "open": sum(1 for b in t["open"] if b["w"] == wid),
                     "clv": round(tot["clv"] / tot["clv_n"], 4) if tot["clv_n"] else None, "clv_n": tot["clv_n"],
                     "roi": round(tot["flat"] / tot["n"], 4) if tot["n"] else None,
                     "staking": trusted(t, wid, "fo"), "extra": trusted(t, wid, "extra")})
    t["summary"] = rows


def run(state, now, pin_events=()):
    t = state.setdefault("tanulo", fresh())
    notes = state["notes"]
    try:
        n = settle(t, now)
        if n:
            notes.append(f"Tanuló: {n} tipp lezárva.")
    except Exception as e:
        notes.append(f"Tanuló, elszámolási hiba: {str(e)[:150]}")
    try:
        refit(t, now)
    except Exception as e:
        notes.append(f"Tanuló, újratanulási hiba: {str(e)[:150]}")
    if t.get("model"):
        for path, group in (("fixtures.csv", "fo"), ("new_league_fixtures.csv", "extra")):
            try:
                rows, stamp = fetch_csv(path)
                key = stamp.isoformat() if stamp else ""
                if not stamp or now - stamp > timedelta(hours=FRESH_HOURS) or t["seen"].get(path) == key:
                    continue
                n, stale = scan(t, rows, group, now, pin_events)
                t["seen"][path] = key
                notes.append(f"Tanuló: friss oddsfájl ({len(rows)} meccs), {n} új tipp"
                             + (f", {stale} kihagyva, mert a Pinnacle már elmozdult." if stale else "."))
            except Exception as e:
                notes.append(f"Tanuló, {path} hiba: {str(e)[:150]}")
    publish(t)


def lines(state):
    """Sorok a heti jelentéshez."""
    t = state.get("tanulo") or {}
    if not t.get("summary"):
        return []
    out = ["", "<b>🧠 Tanuló bot</b>"]
    for r in t["summary"]:
        icon = "⚪" if not r["n"] else "🟢" if r["profit"] > 0 else "🔴"
        out.append(f"{icon} {bot.h(r['name'])}: <b>{bot.ft(r['profit'], True)}</b> ({r['wins']}/{r['n']} nyert, "
                   f"CLV: {bot.pct(r['clv'])}, nyitott: {r['open']})")
    return out


def main():
    rows = load_rows(SEASONS)
    w, n, bets = train(rows)
    print(f"{len(rows)} meccs, {n} tanulósor\nsúlyok: {[round(x, 3) for x in w]}")
    for wid, bs in bets.items():
        print(f"\n{WALLETS[wid]}")
        for name, part in [("összes", bs)] + [(f"{y}/{y + 1}", [b for b in bs if (b[3][0] if b[3][1] >= 7 else b[3][0] - 1) == y])
                                              for y in (2024, 2025, 2026)]:
            s = summary(part)
            if s["n"]:
                print(f"  {name:10} {s['n']:5} tipp | jósolt CLV {s['pred'] * 100:+.2f}% | mért CLV {s['clv'] * 100:+.2f}% "
                      f"| hozam {s['roi'] * 100:+.1f}% (±{s['roi_se'] * 100:.1f})")


if __name__ == "__main__":
    if "--teszt" in sys.argv:
        main()
    else:
        print(__doc__)
