"""
Fogadó bot - GitHub Actions-on futó változat (virtuális pénzzel).
Top 5 liga, Poisson-modell, value betting, Kelly-tört tétezés.
Csak a Python alapkönyvtárát használja.
Kimenet: data.json (ezt olvassa az irányítópult).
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
LEAGUES = {"E0": "Premier League", "SP1": "La Liga", "D1": "Bundesliga",
           "I1": "Serie A", "F1": "Ligue 1"}
SPORTS = {"E0": "soccer_epl", "SP1": "soccer_spain_la_liga", "D1": "soccer_germany_bundesliga",
          "I1": "soccer_italy_serie_a", "F1": "soccer_france_ligue_one"}
SEASONS = ["2324", "2425", "2526", "2627"]   # az utolsó a folyó szezon
BACKTEST_SEASONS = {"2526"}                  # ezen tesztelünk visszamenőleg
START_BANK = 1000.0
MIN_EDGE = 0.05
MAX_EDGE = 0.50
KELLY_FRACTION = 0.25
MAX_STAKE_PCT = 0.03
SHRINK_K = 6
MIN_GAMES = 5
LOOKAHEAD_DAYS = 4
DATA_PATH = "data.json"
# ---------------------------------------------

URL = "https://www.football-data.co.uk/mmz4281/{season}/{league}.csv"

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


def get_odds(row):
    for prefix in ("B365", "Avg"):
        o = [to_float(row.get(prefix + s)) for s in ("H", "D", "A")]
        if all(v and v > 1 for v in o):
            return o
    return None


def load_all():
    matches = []
    for league in LEAGUES:
        for season in SEASONS:
            rows = download(league, season)
            print(f"{LEAGUES[league]} {season}: {len(rows)} meccs")
            for r in rows:
                d = parse_date(r.get("Date", ""))
                hg, ag = to_float(r.get("FTHG")), to_float(r.get("FTAG"))
                if d is None or hg is None or ag is None:
                    continue
                matches.append({"date": d, "league": league, "season": season,
                                "home": r["HomeTeam"], "away": r["AwayTeam"],
                                "hg": int(hg), "ag": int(ag), "odds": get_odds(r)})
    matches.sort(key=lambda m: m["date"])
    return matches


# ---------- modell ----------
def poisson_pmf(k, lam):
    return math.exp(-lam) * lam ** k / math.factorial(k)


def outcome_probs(lam_h, lam_a, max_goals=10):
    ph = pd = pa = 0.0
    for i in range(max_goals + 1):
        pi = poisson_pmf(i, lam_h)
        for j in range(max_goals + 1):
            p = pi * poisson_pmf(j, lam_a)
            if i > j:
                ph += p
            elif i == j:
                pd += p
            else:
                pa += p
    s = ph + pd + pa
    return ph / s, pd / s, pa / s


class Model:
    def __init__(self):
        self.lg = {}
        self.tm = {}

    def predict(self, league, home, away):
        lg = self.lg.get(league)
        th, ta = self.tm.get((league, home)), self.tm.get((league, away))
        if not lg or not th or not ta or lg[2] < 50:
            return None
        if th[2] < MIN_GAMES or ta[5] < MIN_GAMES:
            return None
        lgh, lga = lg[0] / lg[2], lg[1] / lg[2]
        k = SHRINK_K
        h_att = (th[0] + k * lgh) / (th[2] + k) / lgh
        h_def = (th[1] + k * lga) / (th[2] + k) / lga
        a_att = (ta[3] + k * lga) / (ta[5] + k) / lga
        a_def = (ta[4] + k * lgh) / (ta[5] + k) / lgh
        return outcome_probs(lgh * h_att * a_def, lga * a_att * h_def)

    def update(self, league, home, away, hg, ag):
        lg = self.lg.setdefault(league, [0, 0, 0])
        lg[0] += hg; lg[1] += ag; lg[2] += 1
        th = self.tm.setdefault((league, home), [0, 0, 0, 0, 0, 0])
        ta = self.tm.setdefault((league, away), [0, 0, 0, 0, 0, 0])
        th[0] += hg; th[1] += ag; th[2] += 1
        ta[3] += ag; ta[4] += hg; ta[5] += 1


def choose(probs, odds):
    """A legnagyobb előnyű kimenetel, ha az előny a megengedett sávban van."""
    best = None
    for i in range(3):
        edge = probs[i] * odds[i] - 1
        if MIN_EDGE <= edge <= MAX_EDGE and (best is None or edge > best[1]):
            best = (i, edge)
    return best


def stake_for(bank, prob, odds):
    kelly = (prob * odds - 1) / (odds - 1)
    return bank * min(MAX_STAKE_PCT, KELLY_FRACTION * kelly)


# ---------- visszatesztelés ----------
def backtest(matches):
    model = Model()
    bank = START_BANK
    peak, max_dd = bank, 0.0
    n = wins = 0
    staked = 0.0
    curve = []
    for m in matches:
        if m["season"] in BACKTEST_SEASONS and m["odds"]:
            probs = model.predict(m["league"], m["home"], m["away"])
            pick = choose(probs, m["odds"]) if probs else None
            if pick:
                i, _ = pick
                odds = m["odds"][i]
                stake = stake_for(bank, probs[i], odds)
                actual = 0 if m["hg"] > m["ag"] else (1 if m["hg"] == m["ag"] else 2)
                won = actual == i
                bank += stake * (odds - 1) if won else -stake
                staked += stake
                n += 1
                wins += won
                peak = max(peak, bank)
                max_dd = max(max_dd, (peak - bank) / peak)
                curve.append(round(bank, 1))
        model.update(m["league"], m["home"], m["away"], m["hg"], m["ag"])
    step = max(1, len(curve) // 150)
    return {"bets": n, "wins": wins, "staked": round(staked, 1),
            "profit": round(bank - START_BANK, 1),
            "roi": round((bank - START_BANK) / staked, 4) if staked else 0,
            "final_bank": round(bank, 1), "max_dd": round(max_dd, 4),
            "curve": curve[::step]}


# ---------- állapot ----------
def load_state():
    if os.path.exists(DATA_PATH):
        try:
            with open(DATA_PATH, encoding="utf-8") as f:
                s = json.load(f)
            for k, v in (("cash", START_BANK), ("open_bets", []), ("settled", []),
                         ("history", []), ("backtest", {}), ("notes", [])):
                s.setdefault(k, v)
            return s
        except Exception as e:
            print("Állapot beolvasási hiba, újrakezdés:", e)
    return {"start_bank": START_BANK, "cash": START_BANK, "open_bets": [],
            "settled": [], "history": [], "backtest": {}, "notes": []}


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


def place_new(state, model, key, now):
    names = {lg: {t for (l, t) in model.tm if l == lg} for lg in LEAGUES}
    known = {b["id"] for b in state["open_bets"] + state["settled"]}
    labels = ["Hazai", "Döntetlen", "Vendég"]
    placed = 0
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
            best = {}
            for bk in ev.get("bookmakers", []):
                for mk in bk.get("markets", []):
                    if mk.get("key") != "h2h":
                        continue
                    for o in mk.get("outcomes", []):
                        nm, pr = o.get("name"), o.get("price")
                        if nm == ev["home_team"]:
                            i = 0
                        elif nm == ev["away_team"]:
                            i = 2
                        elif nm == "Draw":
                            i = 1
                        else:
                            continue
                        if isinstance(pr, (int, float)) and pr > 1:
                            best[i] = max(best.get(i, 0), pr)
            if len(best) < 3:
                continue
            odds = [best[0], best[1], best[2]]
            probs = model.predict(league, home, away)
            pick = choose(probs, odds) if probs else None
            if not pick:
                continue
            bid = f"{league}|{home}|{away}|{kick.strftime('%Y-%m-%d')}"
            if bid in known:
                continue
            i, edge = pick
            stake = stake_for(state["cash"], probs[i], odds[i])
            if stake < 0.5:
                continue
            state["cash"] -= stake
            state["open_bets"].append({
                "id": bid, "date": kick.strftime("%Y-%m-%d"), "league": league,
                "home": home, "away": away, "pick_idx": i, "pick": labels[i],
                "odds": round(odds[i], 2), "prob": round(probs[i], 3),
                "edge": round(edge, 3), "stake": round(stake, 2)})
            known.add(bid)
            placed += 1
    print(f"Új virtuális fogadás: {placed}")


def main():
    now = datetime.now(timezone.utc)
    matches = load_all()
    if not matches:
        print("Nincs adat, kilépés (az előző állapot marad).")
        return
    state = load_state()
    state["notes"] = []
    state["backtest"] = backtest(matches)
    model = Model()
    for m in matches:
        model.update(m["league"], m["home"], m["away"], m["hg"], m["ag"])
    settle(state, matches, now)
    key = os.environ.get("ODDS_API_KEY", "").strip()
    if key:
        place_new(state, model, key, now)
    else:
        state["notes"].append("Nincs ODDS_API_KEY megadva, élő fogadás nem történt.")
    state["notes"] = list(dict.fromkeys(state["notes"]))[:15]
    equity = state["cash"] + sum(b["stake"] for b in state["open_bets"])
    state["updated"] = now.strftime("%Y-%m-%d %H:%M UTC")
    state["start_bank"] = START_BANK
    state["cash"] = round(state["cash"], 2)
    state["equity"] = round(equity, 2)
    state["history"].append({"t": now.strftime("%m-%d %H:%M"), "equity": round(equity, 2)})
    state["history"] = state["history"][-1500:]
    save_state(state)
    print(f"Kész. Érték: {equity:.2f}, nyitott: {len(state['open_bets'])}, "
          f"lezárt: {len(state['settled'])}")


if __name__ == "__main__":
    main()
