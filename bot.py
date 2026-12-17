"""
Fogadó bot 5. változat - több sport, GitHub Actions-on fut, virtuális pénzzel.

Módszer: a Pinnacle (a legpontosabb fogadóiroda) oddsaiból kiszámolja a valós
esélyt, és akkor fogad, ha egy másik iroda ennél jobb oddsot ad.

Minden piacnak (liga / sport) saját állapota van:
  AKTÍV    - bizonyított előny, valódi (virtuális pénzes) fogadást köt
  PRÓBA    - még nincs bizonyíték: csak papíron fogad, és méri az előnyt
  KIZÁRVA  - a múltbeli adatokon nem volt előny, nem figyeli

Focinál a múltbeli adatokon (football-data.co.uk) azonnal ellenőriz.
Más sportoknál a próbafogadások záróodds-előnye (CLV) dönt.

Kis rizikó: max. 3.0-s odds, fogadásonként max. 1% tét, egyszerre max. 10%
nyitott tét. Vesztés után nincs tétemelés.

ÉRTÉKLISTA (TippmixPro / Vegas.hu): ezek az irodák nincsenek benne az
odds-szolgáltatóban, ezért a bot minden közelgő eseményre kiszámolja a
minimum oddsot (Pinnacle-alapú valós odds + 3% előny). Ha a te irodád ennyit
vagy többet ad, az értékes fogadás.

TELEGRAM: ha be van állítva a TELEGRAM_TOKEN, futásonként legfeljebb 5 tippet
küld, este napi összefoglalót, és szól, ha a számok alapján át lehet állni
valódi pénzre. A tippek eredményét és CLV-jét magától követi.

Csak a Python alapkönyvtárát használja. Kimenet: data.json.
"""
import calendar
import csv
import difflib
import io
import json
import os
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# ---------------- BEÁLLÍTÁSOK ----------------
MODEL_VERSION = 8
START_BANK = 1000.0
MAX_ODDS = 3.0            # ennél nagyobb oddsra nem fogad
MIN_EDGE = 0.03           # min. 3% előny a Pinnacle-ből számolt valós eséllyel szemben
MAX_EDGE = 0.15           # ennél nagyobb "előny" gyanús (elavult odds), kihagyja
KELLY_FRACTION = 0.25
MAX_STAKE_PCT = 0.01      # egy fogadás max. a keret 1%-a
MAX_EXPOSURE = 0.10       # egyszerre max. a keret 10%-a lehet nyitott fogadásban
MIN_CLV = 0.005           # ennyi átlagos záróodds-előny kell az aktiváláshoz
HIST_MIN_BETS = 40        # foci: ennyi múltbeli fogadás kell a döntéshez
LIVE_MIN_BETS = 30        # élő: ennyi mért (próba)fogadás kell a döntéshez
LOOKAHEAD_HOURS = 48      # ennyi órán belül kezdődő eseményekre fogad
VALUE_HOURS = 36          # értéklista: ennyi órán belül kezdődő események
VALUE_MAX_ROWS = 80       # értéklista: legfeljebb ennyi sor
STALE_MINUTES = 90        # ennél régebbi oddsokat nem vesz figyelembe
RUNS_PER_DAY = 3          # a run.yml szerint
DEFAULT_BUDGET = 6        # lekérés futásonként, ha még nem tudjuk a keretet
DATA_PATH = "data.json"
EXCLUDED_BOOKS = ("betfair_ex", "matchbook", "smarkets", "pinnacle")
HIST_SEASONS = ["2425", "2526"]   # foci: ezeken ellenőriz
CUR_SEASONS = ["2526", "2627"]    # foci: ezekből zár le (eredmények)

SOCCER = {  # The Odds API kulcs -> (football-data kód, név)
    "soccer_epl": ("E0", "Premier League"),
    "soccer_efl_champ": ("E1", "Championship"),
    "soccer_england_league1": ("E2", "League One"),
    "soccer_england_league2": ("E3", "League Two"),
    "soccer_spl": ("SC0", "Skót Premiership"),
    "soccer_germany_bundesliga": ("D1", "Bundesliga"),
    "soccer_germany_bundesliga2": ("D2", "2. Bundesliga"),
    "soccer_italy_serie_a": ("I1", "Serie A"),
    "soccer_italy_serie_b": ("I2", "Serie B"),
    "soccer_spain_la_liga": ("SP1", "La Liga"),
    "soccer_spain_segunda_division": ("SP2", "La Liga 2"),
    "soccer_france_ligue_one": ("F1", "Ligue 1"),
    "soccer_france_ligue_two": ("F2", "Ligue 2"),
    "soccer_netherlands_eredivisie": ("N1", "Eredivisie"),
    "soccer_belgium_first_div": ("B1", "Belga liga"),
    "soccer_portugal_primeira_liga": ("P1", "Portugál liga"),
    "soccer_turkey_super_league": ("T1", "Török Süper Lig"),
    "soccer_greece_super_league": ("G1", "Görög Super League"),
}
OTHER = {  # más sportok (próbával indulnak); a tenisz-tornák automatikusan
    "basketball_nba": "NBA (kosárlabda)",
    "basketball_euroleague": "Euroliga (kosárlabda)",
    "icehockey_nhl": "NHL (jégkorong)",
}
TIPS_PER_RUN = 5          # Telegram: legfeljebb ennyi tipp futásonként
GO_LIVE_MIN_TIPS = 50     # átállás: ennyi tipp záró-odds méréssel kell
GO_LIVE_MIN_CLV = 0.01    # átállás: ennyi átlagos CLV kell (a minimum oddsra számolva)
SUMMARY_HOUR_UTC = 19     # napi összefoglaló a 19:00 UTC-s futásnál
TIPPMIX_URL = "https://www.tippmixpro.hu/"   # a tippekben szereplő link
CLOSE_KEEP_DAYS = 3       # záró valós oddsok: ennyi napig látszanak az oldalon
# ---------------------------------------------

FD_URL = "https://www.football-data.co.uk/mmz4281/{season}/{league}.csv"
API = "https://api.the-odds-api.com/v4"

ALIASES = {
    "Manchester United": "Man United", "Manchester City": "Man City",
    "Wolverhampton Wanderers": "Wolves", "Nottingham Forest": "Nott'm Forest",
    "Brighton and Hove Albion": "Brighton", "Tottenham Hotspur": "Tottenham",
    "Newcastle United": "Newcastle", "West Ham United": "West Ham",
    "Leeds United": "Leeds", "Leicester City": "Leicester",
    "Sheffield Wednesday": "Sheffield Weds", "Sheffield United": "Sheffield United",
    "Queens Park Rangers": "QPR", "West Bromwich Albion": "West Brom",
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
    "Saint-Étienne": "St Etienne", "PSV Eindhoven": "PSV Eindhoven", "AZ Alkmaar": "AZ Alkmaar",
    "Sporting Lisbon": "Sp Lisbon", "Sporting CP": "Sp Lisbon", "FC Porto": "Porto",
    "SL Benfica": "Benfica", "Sporting Braga": "Sp Braga", "Vitoria Guimaraes": "Guimaraes",
    "Club Brugge": "Club Brugge", "Royal Antwerp": "Antwerp", "Anderlecht": "Anderlecht",
    "Celtic": "Celtic", "Rangers": "Rangers", "Fenerbahce": "Fenerbahce",
    "Galatasaray": "Galatasaray", "Besiktas JK": "Besiktas", "Olympiakos Piraeus": "Olympiakos",
    "Panathinaikos": "Panathinaikos", "PAOK Thessaloniki": "PAOK", "AEK Athens": "AEK",
}


# ---------- segédek ----------
def utcnow():
    return datetime.now(timezone.utc)


def to_float(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def parse_iso(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def parse_date(s):
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def fair_probs(odds):
    inv = [1 / o for o in odds]
    s = sum(inv)
    return [x / s for x in inv]


def stake_for(bank, prob, odds):
    kelly = (prob * odds - 1) / (odds - 1)
    return max(0.0, bank * min(MAX_STAKE_PCT, KELLY_FRACTION * kelly))


def norm(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    for w in (" fc", "fc ", " afc", " cf", " sc", " ssc", "1. ", " fsv", " ud", " cd", " sv",
              " jk", " sk", " ac", "ac ", "as "):
        s = s.replace(w, " ")
    return " ".join("".join(ch for ch in s if ch.isalnum() or ch == " ").split())


def map_team(name, names):
    if not names:
        return None
    name = ALIASES.get(name, name)
    if name in names:
        return name
    table = {norm(t): t for t in names}
    n = norm(name)
    if n in table:
        return table[n]
    cont = [t for k, t in table.items() if k and (k in n or n in k)]
    if len(cont) == 1:
        return cont[0]
    close = difflib.get_close_matches(n, list(table), n=1, cutoff=0.6)
    return table[close[0]] if close else None


# ---------- football-data (foci múlt + eredmények) ----------
def fd_download(code, season):
    try:
        with urllib.request.urlopen(FD_URL.format(season=season, league=code), timeout=30) as r:
            text = r.read().decode("utf-8", errors="ignore")
        return list(csv.DictReader(io.StringIO(text)))
    except Exception as e:
        print(f"  ! football-data nem elérhető: {code} {season} ({e})")
        return []


def triplet(row, cols):
    o = [to_float(row.get(c)) for c in cols]
    return o if all(v and v > 1 for v in o) else None


def load_soccer():
    """Visszaadja ligánként a múltbeli meccseket és a friss eredményeket."""
    hist, results = {}, {}
    for key, (code, _) in SOCCER.items():
        hist[key], results[key] = [], []
        for season in sorted(set(HIST_SEASONS + CUR_SEASONS)):
            for r in fd_download(code, season):
                d = parse_date(r.get("Date", ""))
                hg, ag = to_float(r.get("FTHG")), to_float(r.get("FTAG"))
                if d is None or hg is None or ag is None or not r.get("HomeTeam"):
                    continue
                m = {"date": d, "home": r["HomeTeam"], "away": r["AwayTeam"],
                     "hg": int(hg), "ag": int(ag)}
                if season in HIST_SEASONS:
                    pin = triplet(r, ("PSH", "PSD", "PSA"))
                    mx = triplet(r, ("MaxH", "MaxD", "MaxA")) or triplet(r, ("BbMxH", "BbMxD", "BbMxA"))
                    close = triplet(r, ("PSCH", "PSCD", "PSCA"))
                    if pin and mx and close:
                        hist[key].append(dict(m, pin=pin, mx=mx, close=close))
                if season in CUR_SEASONS:
                    results[key].append(m)
        print(f"{SOCCER[key][1]}: {len(hist[key])} múltbeli meccs oddsokkal, "
              f"{len(results[key])} eredmény")
    return hist, results


def hist_eval(rows):
    """Ugyanazzal a szabállyal 'fogad' a múltban, és méri a záróodds-előnyt."""
    n = wins = 0
    flat = clv = 0.0
    for m in rows:
        p = fair_probs(m["pin"])
        pc = fair_probs(m["close"])
        best = None
        for i in range(3):
            price = m["mx"][i]
            if price > MAX_ODDS:
                continue
            edge = price * p[i] - 1
            if MIN_EDGE <= edge <= MAX_EDGE and (best is None or edge > best[1]):
                best = (i, edge)
        if not best:
            continue
        i = best[0]
        res = 0 if m["hg"] > m["ag"] else (1 if m["hg"] == m["ag"] else 2)
        won = res == i
        n += 1
        wins += won
        flat += (m["mx"][i] - 1) if won else -1
        clv += m["mx"][i] * pc[i] - 1
    return {"bets": n, "roi": round(flat / n, 4) if n else None,
            "clv": round(clv / n, 4) if n else None, "wins": wins}


# ---------- The Odds API ----------
class Api:
    def __init__(self, key, state):
        self.key = key
        self.state = state
        self.used = 0

    def get(self, path, **params):
        params["apiKey"] = self.key
        url = f"{API}{path}?{urllib.parse.urlencode(params)}"
        with urllib.request.urlopen(url, timeout=30) as r:
            rem = r.headers.get("x-requests-remaining")
            used = r.headers.get("x-requests-last")
            data = json.loads(r.read().decode("utf-8"))
        if rem is not None:
            try:
                self.state["api_remaining"] = int(float(rem))
            except ValueError:
                pass
        try:
            self.used += int(float(used)) if used is not None else 0
        except ValueError:
            pass
        return data


def run_budget(state, now):
    rem = state.get("api_remaining")
    if rem is None:
        return DEFAULT_BUDGET
    days_in_month = calendar.monthrange(now.year, now.month)[1]
    runs_left = max(1, (days_in_month - now.day + 1) * RUNS_PER_DAY)
    return max(0, min(25, rem // runs_left)) if rem > 5 else 0


def event_offer(ev, now):
    """A Pinnacle-ből számolt valós esély és a legjobb elérhető ár kimenetelenként."""
    pin, best = None, {}
    for bk in ev.get("bookmakers", []):
        last = parse_iso(bk.get("last_update", "")) or now
        if (now - last).total_seconds() > STALE_MINUTES * 60:
            continue
        for mk in bk.get("markets", []):
            if mk.get("key") != "h2h":
                continue
            outs = {o.get("name"): o.get("price") for o in mk.get("outcomes", [])
                    if isinstance(o.get("price"), (int, float)) and o.get("price") > 1}
            if bk.get("key") == "pinnacle":
                pin = outs
            elif not any(x in bk.get("key", "") for x in EXCLUDED_BOOKS):
                for nm, pr in outs.items():
                    if pr > best.get(nm, (0, ""))[0]:
                        best[nm] = (pr, bk.get("title", bk.get("key", "")))
    if not pin or len(pin) < 2:
        return None
    names = list(pin)
    fp = dict(zip(names, fair_probs([pin[n] for n in names])))
    return fp, best


# ---------- állapot ----------
def fresh_state():
    return {"model": MODEL_VERSION, "start_bank": START_BANK, "cash": START_BANK,
            "open_bets": [], "settled": [], "history": [], "markets": {},
            "rr": 0, "notes": []}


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


def market(state, key, title):
    m = state["markets"].setdefault(key, {"name": title, "status": "PRÓBA", "hist": None,
                                          "live_n": 0, "live_clv": 0.0, "real_n": 0,
                                          "real_clv": 0.0, "available": False})
    m["name"] = title
    return m


def update_statuses(state):
    for key, m in state["markets"].items():
        h = m.get("hist")
        live_avg = m["live_clv"] / m["live_n"] if m["live_n"] else None
        real_avg = m["real_clv"] / m["real_n"] if m["real_n"] else None
        if h and h["bets"] >= HIST_MIN_BETS:
            status = "AKTÍV" if h["clv"] >= MIN_CLV else "KIZÁRVA"
            # ha élőben bizonyítja magát, a kizárt is visszakerülhet
            if status == "KIZÁRVA" and m["live_n"] >= LIVE_MIN_BETS and live_avg >= MIN_CLV:
                status = "AKTÍV"
        else:
            status = "AKTÍV" if (m["live_n"] >= LIVE_MIN_BETS and live_avg >= MIN_CLV) else "PRÓBA"
        # visszaminősítés, ha élőben elfogyott az előny
        if status == "AKTÍV" and m["real_n"] >= LIVE_MIN_BETS and real_avg < 0:
            status = "PRÓBA"
        m["status"] = status


# ---------- fogadások ----------
def record_clv(state, bet, p_close):
    """Az esemény kezdete előtti utolsó Pinnacle-esély a záróodds-előny méréséhez."""
    first = bet.get("p_close") is None
    old = bet["odds"] * bet["p_close"] - 1 if not first else 0.0
    bet["p_close"] = round(p_close, 4)
    new = bet["odds"] * bet["p_close"] - 1
    m = state["markets"].get(bet["sport"])
    if not m:
        return
    m["live_clv"] += new - old
    if first:
        m["live_n"] += 1
    if not bet["paper"]:
        m["real_clv"] += new - old
        if first:
            m["real_n"] += 1


def process_events(state, sport, events, now, cands):
    by_id = {b["event"]: b for b in state["open_bets"] if b["sport"] == sport}
    for ev in events:
        kick = parse_iso(ev.get("commence_time", ""))
        if not kick:
            continue
        state["_seen"] = state.get("_seen", 0) + 1
        offer = event_offer(ev, now)
        if not offer:
            continue
        state["_pin"] = state.get("_pin", 0) + 1
        fp, best = offer
        # értéklista: minimum odds a TippmixPro / Vegas.hu összevetéshez
        hist = state.setdefault("close_hist", {})
        if kick > now:
            # a már listázott tippek záró valós oddsa: a kezdés előtti utolsó Pinnacle-ár
            for nm, p in fp.items():
                h = hist.get(f"{ev.get('id')}|{nm}")
                if h:
                    h["close_fair"] = round(1 / p, 2)
                    h["hours_before"] = round((kick - now).total_seconds() / 3600, 1)
        if now < kick < now + timedelta(hours=VALUE_HOURS):
            mname = state["markets"].get(sport, {}).get("name", sport)
            for nm, p in fp.items():
                need = (1 + MIN_EDGE) / p
                if need <= MAX_ODDS:
                    hk = f"{ev.get('id')}|{nm}"
                    if hk not in hist:
                        hist[hk] = {"sport": sport, "market": mname,
                                    "commence": kick.strftime("%Y-%m-%dT%H:%MZ"),
                                    "home": ev.get("home_team", ""), "away": ev.get("away_team", ""),
                                    "pick": nm, "first_fair": round(1 / p, 2),
                                    "min_odds": round(need, 2), "close_fair": round(1 / p, 2),
                                    "hours_before": round((kick - now).total_seconds() / 3600, 1)}
                    state["_value"].append({
                        "sport": sport, "market": mname,
                        "commence": kick.strftime("%Y-%m-%dT%H:%MZ"),
                        "home": ev.get("home_team", ""), "away": ev.get("away_team", ""),
                        "pick": nm, "fair": round(1 / p, 2), "min_odds": round(need, 2)})
        # záróodds-előny frissítése a már megkötött fogadásokra
        bet = by_id.get(ev.get("id"))
        if bet and kick > now and bet["pick"] in fp:
            record_clv(state, bet, fp[bet["pick"]])
        if bet or not (now < kick < now + timedelta(hours=LOOKAHEAD_HOURS)):
            continue
        pick = None
        for nm, p in fp.items():
            if nm not in best:
                continue
            price, book = best[nm]
            if price > MAX_ODDS:
                continue
            edge = price * p - 1
            if MIN_EDGE <= edge <= MAX_EDGE and (pick is None or edge > pick[0]):
                pick = (edge, nm, price, book, p)
        if pick:
            cands.append((pick, sport, ev, kick))


def place(state, cands):
    equity = state["cash"] + sum(b["stake"] for b in state["open_bets"] if not b["paper"])
    exposure = sum(b["stake"] for b in state["open_bets"] if not b["paper"])
    placed = paper = skipped = 0
    for (edge, nm, price, book, p), sport, ev, kick in sorted(cands, key=lambda c: -c[0][0]):
        m = state["markets"][sport]
        is_paper = m["status"] != "AKTÍV"
        stake = round(stake_for(equity, p, price), 2)
        if stake < 0.5:
            continue
        if not is_paper and exposure + stake > MAX_EXPOSURE * equity:
            skipped += 1
            continue
        bet = {"event": ev["id"], "sport": sport, "market": m["name"],
               "commence": kick.strftime("%Y-%m-%dT%H:%MZ"), "date": kick.strftime("%Y-%m-%d"),
               "home": ev.get("home_team", ""), "away": ev.get("away_team", ""),
               "pick": nm, "odds": round(price, 2), "book": book, "p_open": round(p, 4),
               "p_close": None, "edge": round(edge, 3), "stake": stake, "paper": is_paper,
               "tip_odds": round((1 + MIN_EDGE) / p, 2), "tip_sent": False}
        if is_paper:
            paper += 1
        else:
            exposure += stake
            state["cash"] -= stake
            placed += 1
        state["open_bets"].append(bet)
        state.setdefault("_new", []).append(bet)
    if skipped:
        state["notes"].append(f"{skipped} lehetőség kimaradt a 10%-os kitettségi plafon miatt.")
    print(f"Új fogadás: {placed} valódi (virtuális pénz), {paper} próba")


def finish(state, bet, won, score):
    if won is None:
        result, profit = "érvénytelen", 0.0
        if not bet["paper"]:
            state["cash"] += bet["stake"]
    else:
        result = "nyert" if won else "vesztett"
        profit = bet["stake"] * (bet["odds"] - 1) if won else -bet["stake"]
        if not bet["paper"] and won:
            state["cash"] += bet["stake"] * bet["odds"]
    bet.update({"result": result, "profit": round(profit, 2), "score": score})
    state["settled"].append(bet)


def settle_soccer(state, results, now):
    still = []
    for b in state["open_bets"]:
        kick = parse_iso(b["commence"])
        if b["sport"] not in SOCCER or not kick or kick > now - timedelta(hours=3):
            still.append(b)
            continue
        rows = results.get(b["sport"], [])
        names = {r["home"] for r in rows} | {r["away"] for r in rows}
        h, a = map_team(b["home"], names), map_team(b["away"], names)
        found = None
        if h and a:
            for r in rows:
                if r["home"] == h and r["away"] == a and abs((r["date"] - kick.replace(tzinfo=None)).days) <= 1:
                    found = r
                    break
        if found:
            res = "home" if found["hg"] > found["ag"] else ("draw" if found["hg"] == found["ag"] else "away")
            pick = "draw" if b["pick"] == "Draw" else ("home" if b["pick"] == b["home"] else "away")
            finish(state, b, res == pick, f"{found['hg']}-{found['ag']}")
        else:
            still.append(b)
    state["open_bets"] = still


def settle_with_scores(state, api, sport, now):
    try:
        data = api.get(f"/sports/{sport}/scores/", daysFrom=3)
    except Exception as e:
        state["notes"].append(f"Eredmény-lekérés sikertelen ({sport}): {e}")
        return
    done = {}
    for ev in data:
        if ev.get("completed") and ev.get("scores"):
            sc = {s.get("name"): to_float(s.get("score")) for s in ev["scores"]}
            done[ev["id"]] = sc
    still = []
    for b in state["open_bets"]:
        sc = done.get(b["event"]) if b["sport"] == sport else None
        if sc and b["home"] in sc and b["away"] in sc and None not in (sc[b["home"]], sc[b["away"]]):
            hs, as_ = sc[b["home"]], sc[b["away"]]
            if b["pick"] == "Draw":
                won = hs == as_
            elif b["pick"] in sc:
                other = as_ if b["pick"] == b["home"] else hs
                won = sc[b["pick"]] > other
            else:
                won = None
            finish(state, b, won, f"{int(hs)}-{int(as_)}")
        else:
            still.append(b)
    state["open_bets"] = still


def void_old(state, now):
    still = []
    for b in state["open_bets"]:
        kick = parse_iso(b["commence"])
        if kick and now - kick > timedelta(days=5):
            finish(state, b, None, "-")
        else:
            still.append(b)
    state["open_bets"] = still


# ---------- Telegram ----------
def tg_call(token, method, params):
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=data)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def tg_chat(state, token):
    cid = os.environ.get("TELEGRAM_CHAT_ID", "").strip() or state.get("tg_chat")
    if cid:
        return cid
    try:
        res = tg_call(token, "getUpdates", {"limit": 50})
        for u in reversed(res.get("result", [])):
            msg = u.get("message") or u.get("my_chat_member") or {}
            chat = msg.get("chat")
            if chat and chat.get("id"):
                state["tg_chat"] = str(chat["id"])
                tg_send(state, token, state["tg_chat"],
                        "✅ <b>A Fogadó bot kapcsolódott.</b>\n"
                        "Ide küldöm a tippeket (naponta 3 ellenőrzés, csak ha van értékes meccs), "
                        "és esténként egy összefoglalót.")
                return state["tg_chat"]
    except Exception as e:
        state["notes"].append(f"Telegram: a csevegés nem található ({e}).")
    state["notes"].append("Telegram: írj a botodnak egy /start üzenetet, hogy megtaláljam.")
    return None


def tg_send(state, token, chat, text):
    try:
        tg_call(token, "sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML",
                                       "disable_web_page_preview": "true"})
        return True
    except Exception as e:
        state["notes"].append(f"Telegram-küldés sikertelen: {e}")
        return False


def h(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def page_url():
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        owner, name = repo.split("/", 1)
        return f"https://{owner.lower()}.github.io/{name}/"
    return ""


def tip_text(b):
    kick = parse_iso(b["commence"])
    try:
        from zoneinfo import ZoneInfo
        local = kick.astimezone(ZoneInfo("Europe/Budapest")).strftime("%m.%d. %H:%M")
    except Exception:
        local = (kick + timedelta(hours=1)).strftime("%m.%d. %H:%M") if kick else b["commence"]
    if b["pick"] == "Draw":
        tip = "X – Döntetlen"
    elif b["pick"] == b["home"]:
        tip = f"1 – {b['pick']}"
    elif b["pick"] == b["away"]:
        tip = f"2 – {b['pick']}"
    else:
        tip = b["pick"]
    search = b["away"] if b["pick"] == b["away"] else b["home"]
    return (f"🎯 <b>{h(b['market'])}</b> · {h(local)}\n"
            f"{h(b['home'])} – {h(b['away'])}\n"
            f"Tipp: <b>{h(tip)}</b>\n"
            f"Csak ha az odds legalább: <b>{b['tip_odds']:.2f}</b>\n"
            f"Tét: a kereted <b>1%</b>-a\n\n"
            f"🔎 Keresd (koppints a másoláshoz): <code>{h(search)}</code>\n"
            f"👉 <a href=\"{TIPPMIX_URL}\">TippmixPro megnyitása</a>")


def tip_stats(state):
    bets = [b for b in state["open_bets"] + state["settled"] if b.get("tip_sent")]
    measured = [b for b in bets if b.get("p_close")]
    clvs = [b["tip_odds"] * b["p_close"] - 1 for b in measured]
    done = [b for b in bets if b.get("result") in ("nyert", "vesztett")]
    profit = sum((b["tip_odds"] - 1) if b["result"] == "nyert" else -1 for b in done)
    avg = sum(clvs) / len(clvs) if clvs else None
    go = len(clvs) >= GO_LIVE_MIN_TIPS and avg is not None and avg >= GO_LIVE_MIN_CLV
    return {"sent": len(bets), "measured": len(clvs), "clv": round(avg, 4) if avg is not None else None,
            "settled": len(done), "wins": sum(1 for b in done if b["result"] == "nyert"),
            "roi": round(profit / len(done), 4) if done else None, "go_live": go}


def telegram(state, now):
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    new = state.pop("_new", [])
    st = tip_stats(state)
    state["tips"] = st
    if not token:
        return
    chat = tg_chat(state, token)
    if not chat:
        return
    sent = 0
    for b in sorted(new, key=lambda b: -b["edge"])[:TIPS_PER_RUN]:
        if tg_send(state, token, chat, tip_text(b)):
            b["tip_sent"] = True
            sent += 1
    st = tip_stats(state)
    state["tips"] = st
    if sent:
        state["notes"].append(f"Telegramra küldve: {sent} tipp.")
    url = page_url()
    if st["go_live"] and not state.get("go_live_told"):
        state["go_live_told"] = True
        tg_send(state, token, chat, "✅ <b>A számok alapján átállhatsz valódi pénzre.</b>\n"
                f"{st['measured']} mért tipp, átlagos CLV {st['clv'] * 100:+.1f}%.\n"
                "Kezdd kis kerettel, és maradj az 1%-os tétnél.")
    today = now.strftime("%Y-%m-%d")
    if now.hour >= SUMMARY_HOUR_UTC and state.get("summary_day") != today:
        state["summary_day"] = today
        clv = f"{st['clv'] * 100:+.1f}%" if st["clv"] is not None else "még nincs"
        roi = f"{st['roi'] * 100:+.1f}%" if st["roi"] is not None else "még nincs"
        status = "IGEN ✅" if st["go_live"] else f"MÉG NEM (kell: {GO_LIVE_MIN_TIPS} mért tipp és +1% CLV)"
        tg_send(state, token, chat,
                "📊 <b>Napi összefoglaló</b>\n"
                f"Küldött tippek: {st['sent']} · lezárt: {st['settled']} (nyert: {st['wins']})\n"
                f"ROI (a minimum oddsra számolva): {roi}\n"
                f"Átlagos CLV: {clv} ({st['measured']} mért)\n"
                f"Átállás valódi pénzre: {status}"
                + (f"\n{url}" if url else ""))


# ---------- futás ----------
def main():
    now = utcnow()
    state = load_state()
    state["notes"] = []

    # 1) foci: múltbeli ellenőrzés + eredmények
    hist, results = load_soccer()
    for key, (code, name) in SOCCER.items():
        m = market(state, key, name)
        if hist.get(key):
            m["hist"] = hist_eval(hist[key])
    settle_soccer(state, results, now)

    key = os.environ.get("ODDS_API_KEY", "").strip()
    if not key:
        state["notes"].append("Nincs ODDS_API_KEY megadva, élő figyelés nem történt.")
    else:
        api = Api(key, state)
        # 2) melyik sport aktív most (ez a lekérés ingyenes)
        available = {}
        try:
            for s in api.get("/sports"):
                k = s.get("key", "")
                if not s.get("active") or s.get("has_outrights"):
                    continue
                if k in SOCCER:
                    available[k] = SOCCER[k][1]
                elif k in OTHER:
                    available[k] = OTHER[k]
                elif k.startswith("tennis_"):
                    available[k] = s.get("title", k) + " (tenisz)"
        except Exception as e:
            state["notes"].append(f"Sportlista lekérése sikertelen: {e}")
        for m in state["markets"].values():
            m["available"] = False
        for k, title in available.items():
            market(state, k, title)["available"] = True
        update_statuses(state)

        budget = run_budget(state, now)
        spent = 0
        # 3) eredmények a nem foci (vagy nem párosítható) fogadásokhoz
        due = sorted({b["sport"] for b in state["open_bets"]
                      if parse_iso(b["commence"]) and parse_iso(b["commence"]) < now - timedelta(hours=4)
                      and (b["sport"] not in SOCCER or parse_iso(b["commence"]) < now - timedelta(days=2))})
        for sport in due:
            if spent + 2 > budget:
                break
            settle_with_scores(state, api, sport, now)
            spent += 2

        # 4) melyik piacokat kérjük le: előbb ahol hamarosan kezdődő fogadásunk van,
        #    aztán az aktívak, végül a próbák (körbe-körbe)
        soon = [b["sport"] for b in state["open_bets"]
                if parse_iso(b["commence"]) and now < parse_iso(b["commence"]) < now + timedelta(hours=8)]
        soon += [h["sport"] for h in state.get("close_hist", {}).values()
                 if parse_iso(h["commence"]) and now < parse_iso(h["commence"]) < now + timedelta(hours=8)]
        active = [k for k, m in state["markets"].items() if m["available"] and m["status"] == "AKTÍV"]
        trial = sorted(k for k, m in state["markets"].items() if m["available"] and m["status"] == "PRÓBA")
        if trial:
            r = state.get("rr", 0) % len(trial)
            trial = trial[r:] + trial[:r]
        order = []
        for k in soon + sorted(active) + trial:
            if k not in order and state["markets"].get(k, {}).get("available"):
                order.append(k)
        cands, fetched = [], []
        state["_value"] = []
        for sport in order:
            if spent + 1 > budget:
                break
            try:
                events = api.get(f"/sports/{sport}/odds/", regions="eu", markets="h2h",
                                 oddsFormat="decimal")
            except Exception as e:
                state["notes"].append(f"Odds-lekérés sikertelen ({sport}): {e}")
                spent += 1
                continue
            spent += 1
            fetched.append(sport)
            process_events(state, sport, events, now, cands)
        state["rr"] = state.get("rr", 0) + max(1, len([k for k in fetched if k in trial]))
        update_statuses(state)
        place(state, cands)
        # értéklista: a most lekért piacok friss sorai + a többi piac még érvényes sorai
        keep = [v for v in state.get("value_list", [])
                if v["sport"] not in fetched and parse_iso(v["commence"]) and parse_iso(v["commence"]) > now]
        vl = sorted(keep + state.pop("_value", []), key=lambda v: (v["commence"], v["market"]))
        state["value_list"] = vl[:VALUE_MAX_ROWS]
        state["value_updated"] = now.strftime("%Y-%m-%d %H:%M UTC")
        hist = state.get("close_hist", {})
        for k in [k for k, h in hist.items()
                  if not parse_iso(h["commence"]) or now - parse_iso(h["commence"]) > timedelta(days=CLOSE_KEEP_DAYS)]:
            del hist[k]
        started = [h for h in hist.values() if parse_iso(h["commence"]) <= now]
        state["closing_list"] = sorted(started, key=lambda h: h["commence"], reverse=True)[:150]
        seen, pin = state.pop("_seen", 0), state.pop("_pin", 0)
        if seen and not pin:
            state["notes"].append(f"Figyelem: {seen} eseményből egyiknél sem volt friss Pinnacle-odds, "
                                  "így nem lehetett értékelni.")
        state["notes"].insert(0, f"Ebben a futásban {len(fetched)} piacot nézett meg "
                                 f"(keret: {budget} lekérés, maradt a hónapra: "
                                 f"{state.get('api_remaining', '?')}).")

    void_old(state, now)
    update_statuses(state)
    telegram(state, now)
    state["settled"] = state["settled"][-1000:]
    state["notes"] = list(dict.fromkeys(state["notes"]))[:15]
    state["cash"] = round(state["cash"], 2)
    equity = round(state["cash"] + sum(b["stake"] for b in state["open_bets"] if not b["paper"]), 2)
    state["updated"] = now.strftime("%Y-%m-%d %H:%M UTC")
    state["start_bank"] = START_BANK
    state["equity"] = equity
    state["history"].append({"t": now.strftime("%m-%d %H:%M"), "equity": equity})
    state["history"] = state["history"][-1500:]
    save_state(state)
    act = [m["name"] for m in state["markets"].values() if m["status"] == "AKTÍV"]
    print(f"Kész. Érték: {equity:.2f}. Aktív piacok: {', '.join(act) or 'nincs'}")


if __name__ == "__main__":
    main()
