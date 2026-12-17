"""
Fogadó bot 2. változat - GitHub Actions-on fut, virtuális pénzzel.

Mi változott az 1. változathoz képest:
- Folyamatosan tanuló Poisson-modell (a friss formát jobban súlyozza).
- A modell becslését összeveti a piaccal (fogadóirodák átlagos esélyei),
  és csak akkor fogad, ha a kettő együtt is elég előnyt mutat.
- A beállításokat a bot maga választja ki a 2024/25-ös szezonon, majd
  a 2025/26-os szezonon ellenőrzi (ezt a választáskor nem látta).
- Kétféle "igazság-mércét" próbál: a fogadóirodák átlagát és a Pinnacle-t
  (a legpontosabb iroda). Akkor fogad, ha egy másik iroda jobb oddsot ad,
  mint ami a mérce szerint járna.
- Biztonsági zár: csak akkor köt élő fogadást, ha az ellenőrző szezonban
  bizonyítottan volt előnye (pozitív záróodds-előny). Különben pihen.
- Kis rizikó: max. 3.0-s odds, fogadásonként max. 1% tét,
  egyszerre max. 10% lehet nyitott fogadásban. Nincs tétemelés vesztés után.

Csak a Python alapkönyvtárát használja. Kimenet: data.json.
"""
import csv
import difflib
import io
import json
import math
import os
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# ---------------- BEÁLLÍTÁSOK ----------------
MODEL_VERSION = 4
LEAGUES = {"E0": "Premier League", "SP1": "La Liga", "D1": "Bundesliga",
           "I1": "Serie A", "F1": "Ligue 1"}
SPORTS = {"E0": "soccer_epl", "SP1": "soccer_spain_la_liga", "D1": "soccer_germany_bundesliga",
          "I1": "soccer_italy_serie_a", "F1": "soccer_france_ligue_one"}
SEASONS = ["2223", "2324", "2425", "2526", "2627"]  # az utolsó a folyó szezon
VALID_SEASON = "2425"     # ezen választja ki a beállítást
TEST_SEASON = "2526"      # ezen ellenőrzi (ezt a választáskor nem látja)
START_BANK = 1000.0
KELLY_FRACTION = 0.25
MAX_STAKE_PCT = 0.01      # egy fogadás max. a keret 1%-a
MAX_ODDS = 3.0            # ennél nagyobb oddsra nem fogad
MAX_EXPOSURE = 0.10       # egyszerre max. a keret 10%-a lehet nyitott fogadásban
MIN_GAMES = 6             # ennyi meccs kell csapatonként az adatokban
MIN_VALID_BETS = 60       # legalább ennyi fogadás kell egy beállítás értékeléséhez
LOOKAHEAD_DAYS = 4
DATA_PATH = "data.json"
EXCLUDED_BOOKS = ("betfair_ex", "matchbook", "smarkets")  # tőzsdék kihagyva

# a kipróbált beállítások
GRID_LR = [0.03, 0.06]              # tanulási sebesség (mennyire gyorsan reagál a formára)
GRID_W = [0.0, 0.2, 0.35]           # saját modell súlya (0 = csak a piac)
GRID_REF = ["avg", "pin"]          # igazság-mérce: irodák átlaga vagy Pinnacle
MIN_TEST_CLV = 0.005               # ennyi záróodds-előny kell az ellenőrző szezonban
GRID_EDGE = [0.02, 0.04, 0.07]      # minimális előny
# ---------------------------------------------

URL = "https://www.football-data.co.uk/mmz4281/{season}/{league}.csv"
LABELS = ["Hazai", "Döntetlen", "Vendég"]

ALIASES = {
    "Manchester United": "Man United", "Manchester City": "Man City",
    "Wolverhampton Wanderers": "Wolves", "Nottingham Forest": "Nott'm Forest",
    "Brighton and Hove Albion": "Brighton", "Tottenham Hotspur": "Tottenham",
    "Newcastle United": "Newcastle", "West Ham United": "West Ham",
    "Leeds United": "Leeds", "Leicester City": "Leicester",
    "Atlético Madrid": "Ath Madrid", "Athletic Bilbao": "Ath Bilbao",
    "Real Betis": "Betis", "Real Sociedad": "Sociedad", "Rayo Vallecano": "Vallecano",
    "Celta Vigo": "Celta", "Espanyol": "Espanol",
    "Borussia Dortmund": "Dortmund", "Bayer Leverkusen": "Leverkusen",
    "Borussia Monchengladbach": "M'gladbach", "Eintracht Frankfurt": "Ein Frankfurt",
    "FSV Mainz 05": "Mainz", "1. FC Köln": "FC Koln", "1. FC Heidenheim": "Heidenheim",
    "FC St. Pauli": "St Pauli", "VfB Stuttgart": "Stuttgart", "VfL Wolfsburg": "Wolfsburg",
    "TSG Hoffenheim": "Hoffenheim", "FC Augsburg": "Augsburg", "SC Freiburg": "Freiburg",
    "Inter Milan": "Inter", "AC Milan": "Milan", "AS Roma": "Roma", "Hellas Verona": "Verona",
    "Paris Saint Germain": "Paris SG", "Paris Saint-Germain": "Paris SG",
    "Olympique Marseille": "Marseille", "Olympique Lyonnais": "Lyon", "AS Monaco": "Monaco",
    "Stade Rennais": "Rennes", "RC Lens": "Lens", "LOSC Lille": "Lille", "OGC Nice": "Nice",
    "Stade Brestois 29": "Brest", "FC Nantes": "Nantes", "Angers SCO": "Angers",
    "Le Havre AC": "Le Havre", "AJ Auxerre": "Auxerre", "RC Strasbourg": "Strasbourg",
    "Saint-Étienne": "St Etienne",
}


# ---------- adatok ----------
def download(league, season):
    try:
        with urllib.request.urlopen(URL.format(season=season, league=league), timeout=30) as r:
            text = r.read().decode("utf-8", errors="ignore")
        return list(csv.DictReader(io.StringIO(text)))
    except Exception as e:
        print(f"  ! Nem sikerült: {league} {season} ({e})")
        return []


def parse_date(s):
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def to_float(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def odds_triplet(row, prefixes):
    for p in prefixes:
        o = [to_float(row.get(p[0])), to_float(row.get(p[1])), to_float(row.get(p[2]))]
        if all(v and v > 1 for v in o):
            return o
    return None


AVG_COLS = [("AvgH", "AvgD", "AvgA"), ("BbAvH", "BbAvD", "BbAvA"), ("B365H", "B365D", "B365A")]
MAX_COLS = [("MaxH", "MaxD", "MaxA"), ("BbMxH", "BbMxD", "BbMxA"), ("B365H", "B365D", "B365A")]
PIN_COLS = [("PSH", "PSD", "PSA")]
CLOSE_COLS = [("PSCH", "PSCD", "PSCA"), ("AvgCH", "AvgCD", "AvgCA"), ("B365CH", "B365CD", "B365CA")]


def load_all():
    matches = []
    for league in LEAGUES:
        for season in SEASONS:
            rows = download(league, season)
            print(f"{LEAGUES[league]} {season}: {len(rows)} meccs")
            for r in rows:
                d = parse_date(r.get("Date", ""))
                hg, ag = to_float(r.get("FTHG")), to_float(r.get("FTAG"))
                if d is None or hg is None or ag is None or not r.get("HomeTeam"):
                    continue
                matches.append({"date": d, "league": league, "season": season,
                                "home": r["HomeTeam"], "away": r["AwayTeam"],
                                "hg": int(hg), "ag": int(ag),
                                "avg": odds_triplet(r, AVG_COLS),
                                "max": odds_triplet(r, MAX_COLS),
                                "close": odds_triplet(r, CLOSE_COLS),
                                "pin": odds_triplet(r, PIN_COLS)})
    matches.sort(key=lambda m: m["date"])
    return matches


# ---------- modell ----------
def poisson_pmf(k, lam):
    return math.exp(-lam) * lam ** k / math.factorial(k)


def outcome_probs(lam_h, lam_a, max_goals=10):
    ph_ = [poisson_pmf(i, lam_h) for i in range(max_goals + 1)]
    pa_ = [poisson_pmf(j, lam_a) for j in range(max_goals + 1)]
    ph = pd = pa = 0.0
    for i in range(max_goals + 1):
        for j in range(max_goals + 1):
            p = ph_[i] * pa_[j]
            if i > j:
                ph += p
            elif i == j:
                pd += p
            else:
                pa += p
    s = ph + pd + pa
    return [ph / s, pd / s, pa / s]


class Model:
    """Folyamatosan tanuló Poisson-modell: minden meccs után kicsit igazít
    a csapatok támadó- és védőerején. A friss meccsek többet számítanak."""

    def __init__(self, lr):
        self.lr = lr
        self.att, self.dfn, self.games = {}, {}, {}
        self.avg = {}      # liga -> [hazai gólátlag, vendég gólátlag]
        self.seen = {}     # liga -> lejátszott meccsek
        self.last = {}     # (liga, csapat) -> utolsó meccs dátuma
        self.count = 0

    def _team(self, league, team):
        key = (league, team)
        if key not in self.att:
            # új csapat egy már futó ligában = valószínűleg feljutó, gyengébb
            start = -0.15 if self.seen.get(league, 0) > 300 else 0.0
            self.att[key], self.dfn[key], self.games[key] = start, start, 0
        return key

    def lambdas(self, league, home, away):
        a = self.avg.get(league, [1.5, 1.2])
        h, w = self._team(league, home), self._team(league, away)
        lh = a[0] * math.exp(self.att[h] - self.dfn[w])
        la = a[1] * math.exp(self.att[w] - self.dfn[h])
        return min(max(lh, 0.1), 6), min(max(la, 0.1), 6)

    def predict(self, league, home, away):
        h, w = self._team(league, home), self._team(league, away)
        if self.games[h] < MIN_GAMES or self.games[w] < MIN_GAMES or self.seen.get(league, 0) < 150:
            return None
        return outcome_probs(*self.lambdas(league, home, away))

    def update(self, league, home, away, hg, ag, date):
        lh, la = self.lambdas(league, home, away)
        h, w = self._team(league, home), self._team(league, away)
        eh = max(-3.0, min(3.0, hg - lh))
        ea = max(-3.0, min(3.0, ag - la))
        lr = self.lr
        self.att[h] += lr * eh
        self.dfn[w] -= lr * eh
        self.att[w] += lr * ea
        self.dfn[h] -= lr * ea
        self.games[h] += 1
        self.games[w] += 1
        a = self.avg.setdefault(league, [1.5, 1.2])
        a[0] = 0.995 * a[0] + 0.005 * hg
        a[1] = 0.995 * a[1] + 0.005 * ag
        self.seen[league] = self.seen.get(league, 0) + 1
        self.last[h] = self.last[w] = date
        self.count += 1
        if self.count % 50 == 0:
            self._recenter(date)

    def _recenter(self, date):
        # az erősségek átlaga maradjon 0 ligánként (az aktív csapatokra)
        for league in LEAGUES:
            keys = [k for k in self.att if k[0] == league and
                    (date - self.last.get(k, date)).days < 400]
            if not keys:
                continue
            ma = sum(self.att[k] for k in keys) / len(keys)
            md = sum(self.dfn[k] for k in keys) / len(keys)
            for k in self.att:
                if k[0] == league:
                    self.att[k] -= ma
                    self.dfn[k] -= md


def market_probs(avg_odds):
    inv = [1 / o for o in avg_odds]
    s = sum(inv)
    return [x / s for x in inv]


def blend(model_p, market_p, w):
    return [w * m + (1 - w) * k for m, k in zip(model_p, market_p)]


def choose(p, price, min_edge):
    best = None
    for i in range(3):
        if price[i] > MAX_ODDS:
            continue
        edge = p[i] * price[i] - 1
        if edge >= min_edge and (best is None or edge > best[1]):
            best = (i, edge)
    return best


def stake_for(bank, prob, odds):
    kelly = (prob * odds - 1) / (odds - 1)
    return max(0.0, bank * min(MAX_STAKE_PCT, KELLY_FRACTION * kelly))


# ---------- visszatesztelés ----------
def precompute(matches, lr):
    """Végigmegy a meccseken, és minden meccsnél feljegyzi a modell
    előrejelzését (a meccs előtti tudással)."""
    model = Model(lr)
    rows = []
    for m in matches:
        if m["season"] in (VALID_SEASON, TEST_SEASON) and m["avg"] and m["max"]:
            p = model.predict(m["league"], m["home"], m["away"])
            if p:
                res = 0 if m["hg"] > m["ag"] else (1 if m["hg"] == m["ag"] else 2)
                close = market_probs(m["close"]) if m["close"] else None
                mkt = {"avg": market_probs(m["avg"]),
                       "pin": market_probs(m["pin"]) if m["pin"] else None}
                rows.append((m["season"], p, mkt, m["max"], res, close, m["date"].date()))
        model.update(m["league"], m["home"], m["away"], m["hg"], m["ag"], m["date"])
    return rows


def simulate(rows, season, w, min_edge, ref):
    bank, peak, max_dd = START_BANK, START_BANK, 0.0
    n = wins = 0
    staked = flat = 0.0
    clv_sum, clv_n = 0.0, 0
    curve = []
    day, day_stake = None, 0.0
    for s, p_model, mkt, price, res, close, date in rows:
        p_mkt = mkt[ref]
        if s != season or p_mkt is None:
            continue
        if date != day:
            day, day_stake = date, 0.0
        p = blend(p_model, p_mkt, w)
        pick = choose(p, price, min_edge)
        if not pick:
            continue
        i, _ = pick
        stake = stake_for(bank, p[i], price[i])
        if day_stake + stake > MAX_EXPOSURE * bank:
            continue
        day_stake += stake
        won = res == i
        if close:
            clv_sum += price[i] * close[i] - 1
            clv_n += 1
        flat += (price[i] - 1) if won else -1
        bank += stake * (price[i] - 1) if won else -stake
        staked += stake
        n += 1
        wins += won
        peak = max(peak, bank)
        max_dd = max(max_dd, (peak - bank) / peak)
        curve.append(round(bank, 1))
    step = max(1, len(curve) // 150)
    return {"bets": n, "wins": wins, "staked": round(staked, 1),
            "flat_roi": round(flat / n, 4) if n else 0,
            "clv": round(clv_sum / clv_n, 4) if clv_n >= 20 else None,
            "profit": round(bank - START_BANK, 1),
            "roi": round((bank - START_BANK) / staked, 4) if staked else 0,
            "final_bank": round(bank, 1), "max_dd": round(max_dd, 4),
            "curve": curve[::step]}


def select_config(matches):
    best = None
    cache = {}
    for lr in GRID_LR:
        cache[lr] = precompute(matches, lr)
        for ref in GRID_REF:
            for w in GRID_W:
                for e in GRID_EDGE:
                    v = simulate(cache[lr], VALID_SEASON, w, e, ref)
                    if v["bets"] < MIN_VALID_BETS:
                        continue
                    score = v["clv"] if v["clv"] is not None else v["flat_roi"]
                    if best is None or score > best[2]:
                        best = (v, {"lr": lr, "w": w, "edge": e, "ref": ref}, score)
    if best is None:
        cfg = {"lr": GRID_LR[0], "w": GRID_W[-1], "edge": GRID_EDGE[-1], "ref": "avg"}
        valid = simulate(cache[cfg["lr"]], VALID_SEASON, cfg["w"], cfg["edge"], cfg["ref"])
    else:
        valid, cfg, _ = best
    test = simulate(cache[cfg["lr"]], TEST_SEASON, cfg["w"], cfg["edge"], cfg["ref"])
    return cfg, valid, test


# ---------- állapot ----------
def fresh_state():
    return {"model": MODEL_VERSION, "start_bank": START_BANK, "cash": START_BANK,
            "open_bets": [], "settled": [], "history": [], "backtest": {}, "notes": []}


def load_state():
    if os.path.exists(DATA_PATH):
        try:
            with open(DATA_PATH, encoding="utf-8") as f:
                s = json.load(f)
            if s.get("model") != MODEL_VERSION:
                print("Új modellváltozat: az állapot újraindul.")
                return fresh_state()
            for k, v in fresh_state().items():
                s.setdefault(k, v)
            return s
        except Exception as e:
            print("Állapot beolvasási hiba, újrakezdés:", e)
    return fresh_state()


def save_state(state):
    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, separators=(",", ":"))


# ---------- lezárás ----------
def settle(state, matches, now):
    idx = {}
    for m in matches:
        idx.setdefault((m["league"], m["home"], m["away"]), []).append(m)
    still = []
    for b in state["open_bets"]:
        d = datetime.strptime(b["date"], "%Y-%m-%d")
        found = None
        for m in idx.get((b["league"], b["home"], b["away"]), []):
            if abs((m["date"] - d).days) <= 1:
                found = m
                break
        if found:
            actual = 0 if found["hg"] > found["ag"] else (1 if found["hg"] == found["ag"] else 2)
            won = actual == b["pick_idx"]
            profit = b["stake"] * (b["odds"] - 1) if won else -b["stake"]
            if won:
                state["cash"] += b["stake"] * b["odds"]
            b.update({"result": "nyert" if won else "vesztett", "profit": round(profit, 2),
                      "score": f"{found['hg']}-{found['ag']}"})
            state["settled"].append(b)
        elif (now.replace(tzinfo=None) - d).days > 10:
            state["cash"] += b["stake"]
            b.update({"result": "érvénytelen", "profit": 0, "score": "-"})
            state["settled"].append(b)
        else:
            still.append(b)
    state["open_bets"] = still
    state["settled"] = state["settled"][-1000:]


# ---------- élő oddsok ----------
def norm(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    for w in (" fc", "fc ", " afc", " cf", " sc", " ssc", "1. ", " fsv", " ud", " cd", " sv"):
        s = s.replace(w, " ")
    return "".join(ch for ch in s if ch.isalnum() or ch == " ").strip()


def map_team(name, league, model_names):
    name = ALIASES.get(name, name)
    if name in model_names[league]:
        return name
    table = {norm(t): t for t in model_names[league]}
    n = norm(name)
    if n in table:
        return table[n]
    cont = [t for k, t in table.items() if k and (k in n or n in k)]
    if len(cont) == 1:
        return cont[0]
    close = difflib.get_close_matches(n, list(table), n=1, cutoff=0.6)
    return table[close[0]] if close else None


def fetch_odds(sport, key):
    q = urllib.parse.urlencode({"apiKey": key, "regions": "eu", "markets": "h2h",
                                "oddsFormat": "decimal"})
    url = f"https://api.the-odds-api.com/v4/sports/{sport}/odds/?{q}"
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def event_odds(ev):
    """Visszaadja az átlagos, a legjobb és a Pinnacle oddsokat (hazai, döntetlen, vendég)."""
    prices = {0: [], 1: [], 2: []}
    pin = None
    for bk in ev.get("bookmakers", []):
        if any(x in bk.get("key", "") for x in EXCLUDED_BOOKS):
            continue
        for mk in bk.get("markets", []):
            if mk.get("key") != "h2h":
                continue
            got = {}
            for o in mk.get("outcomes", []):
                nm, pr = o.get("name"), o.get("price")
                if not isinstance(pr, (int, float)) or pr <= 1:
                    continue
                if nm == ev["home_team"]:
                    got[0] = pr
                elif nm == ev["away_team"]:
                    got[2] = pr
                elif nm == "Draw":
                    got[1] = pr
            if len(got) == 3:
                if bk.get("key") == "pinnacle":
                    pin = [got[0], got[1], got[2]]
                for i in range(3):
                    prices[i].append(got[i])
    if len(prices[0]) < 3:
        return None, None, None
    avg = [sum(prices[i]) / len(prices[i]) for i in range(3)]
    best = [max(prices[i]) for i in range(3)]
    return avg, best, pin


def place_new(state, model, cfg, key, now):
    names = {lg: {t for (l, t) in model.att if l == lg and model.games[(l, t)] > 0}
             for lg in LEAGUES}
    known = {b["id"] for b in state["open_bets"] + state["settled"]}
    placed = 0
    cands = []
    for league, sport in SPORTS.items():
        try:
            events = fetch_odds(sport, key)
        except Exception as e:
            state["notes"].append(f"Odds-lekérés sikertelen ({LEAGUES[league]}): {e}")
            continue
        for ev in events:
            try:
                kick = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
            except Exception:
                continue
            if not (now < kick < now + timedelta(days=LOOKAHEAD_DAYS)):
                continue
            home = map_team(ev["home_team"], league, names)
            away = map_team(ev["away_team"], league, names)
            if not home or not away:
                miss = ev["home_team"] if not home else ev["away_team"]
                state["notes"].append(f"Nem párosítható csapat: {miss} ({LEAGUES[league]})")
                continue
            avg, best, pin = event_odds(ev)
            if not avg:
                continue
            ref_odds = pin if cfg["ref"] == "pin" else avg
            if not ref_odds:
                continue
            p_mkt = market_probs(ref_odds)
            if cfg["w"] > 0:
                p_model = model.predict(league, home, away)
                if not p_model:
                    continue
                p = blend(p_model, p_mkt, cfg["w"])
            else:
                p = p_mkt
            pick = choose(p, best, cfg["edge"])
            if not pick:
                continue
            bid = f"{league}|{home}|{away}|{kick.strftime('%Y-%m-%d')}"
            if bid in known:
                continue
            i, edge = pick
            cands.append((edge, bid, kick, league, home, away, i, best[i], p[i]))
            known.add(bid)
    # a legerősebb lehetőségek előre, amíg a kitettségi plafon engedi
    equity = state["cash"] + sum(b["stake"] for b in state["open_bets"])
    exposure = sum(b["stake"] for b in state["open_bets"])
    skipped = 0
    for edge, bid, kick, league, home, away, i, price, prob in sorted(cands, reverse=True):
        stake = round(stake_for(equity, prob, price), 2)
        if stake < 0.5:
            continue
        if exposure + stake > MAX_EXPOSURE * equity:
            skipped += 1
            continue
        exposure += stake
        state["cash"] -= stake
        state["open_bets"].append({
            "id": bid, "date": kick.strftime("%Y-%m-%d"), "league": league,
            "home": home, "away": away, "pick_idx": i, "pick": LABELS[i],
            "odds": round(price, 2), "prob": round(prob, 3),
            "edge": round(edge, 3), "stake": stake})
        placed += 1
    if skipped:
        state["notes"].append(f"{skipped} további lehetőség kimaradt a 10%-os kitettségi plafon miatt.")
    print(f"Új virtuális fogadás: {placed}")


def pct(x):
    return f"{x * 100:+.1f}%"


def main():
    now = datetime.now(timezone.utc)
    matches = load_all()
    if not matches:
        print("Nincs adat, kilépés (az előző állapot marad).")
        return
    state = load_state()
    state["notes"] = []

    cfg, valid, test = select_config(matches)
    state["backtest"] = test
    state["config"] = cfg
    ref_name = "Pinnacle" if cfg["ref"] == "pin" else "irodák átlaga"
    state["notes"].append(
        f"Választott beállítás: mérce {ref_name}, saját modell súlya {int(cfg['w'] * 100)}%, "
        f"min. előny {int(cfg['edge'] * 100)}%, tanulás {cfg['lr']}.")
    for name, r in (("Kiválasztó szezon (2024/25)", valid), ("Ellenőrző szezon (2025/26)", test)):
        clv = pct(r["clv"]) if r["clv"] is not None else "nincs adat"
        state["notes"].append(f"{name}: {r['bets']} fogadás, ROI {pct(r['flat_roi'])} (fix téttel), "
                              f"záróodds-előny (CLV) {clv}.")
    good = test["clv"] if test["clv"] is not None else test["flat_roi"]
    active = good >= MIN_TEST_CLV and test["bets"] >= 30
    state["active"] = active
    if active:
        state["notes"].append("AKTÍV: az ellenőrző szezonban bizonyított előnye volt, ezért fogad. "
                              "Ez sem garancia, figyeld az élő eredményt is.")
    else:
        state["notes"].append("PIHENŐ MÓD: az ellenőrző szezonban nem volt bizonyított előny, "
                              "ezért nem köt új fogadást (így nem is veszít).")

    model = Model(cfg["lr"])
    for m in matches:
        model.update(m["league"], m["home"], m["away"], m["hg"], m["ag"], m["date"])
    settle(state, matches, now)
    key = os.environ.get("ODDS_API_KEY", "").strip()
    if key and active:
        place_new(state, model, cfg, key, now)
    elif not active:
        pass
    else:
        state["notes"].append("Nincs ODDS_API_KEY megadva, élő fogadás nem történt.")
    state["notes"] = list(dict.fromkeys(state["notes"]))[:15]

    state["cash"] = round(state["cash"], 2)
    equity = round(state["cash"] + sum(b["stake"] for b in state["open_bets"]), 2)
    state["updated"] = now.strftime("%Y-%m-%d %H:%M UTC")
    state["start_bank"] = START_BANK
    state["equity"] = equity
    state["history"].append({"t": now.strftime("%m-%d %H:%M"), "equity": equity})
    state["history"] = state["history"][-1500:]
    save_state(state)
    print(f"Kész. Érték: {equity:.2f}, nyitott: {len(state['open_bets'])}, "
          f"lezárt: {len(state['settled'])}")
    print("Beállítás:", cfg, "| kiválasztó:", valid["flat_roi"], "| ellenőrző:", test["flat_roi"])


if __name__ == "__main__":
    main()
