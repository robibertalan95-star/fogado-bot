"""
Fogadó bot 6. változat - több sport ÉS több piac (1X2, gólszám, hendikep),
GitHub Actions-on fut, virtuális pénzzel.

Módszer: a Pinnacle (a legpontosabb fogadóiroda) oddsaiból kiszámolja a valós
esélyt, és akkor fogad, ha egy másik iroda ennél jobb oddsot ad.

PIACOK (a The Odds API-ból; a MARKETS_SOCCER sorban lehet ki/be kapcsolni):
  1X2       - ki nyer (h2h)
  GÓLSZÁM   - több / kevesebb mint X gól (totals), csak fél vonalak (pl. 2.5)
  HENDIKEP  - ázsiai hendikep (spreads), csak fél vonalak és a 0-s vonal
              (0 = "döntetlennél a tét visszajár"). Negyedes vonal (pl. -0.25)
              soha, mert a TippmixPro-n nincs ilyen.

Minden liga + piac párosnak saját állapota van:
  AKTÍV    - bizonyított előny, valódi (virtuális pénzes) fogadást köt
  PRÓBA    - még nincs bizonyíték: csak papíron fogad, és méri az előnyt
  KIZÁRVA  - a múltbeli adatokon nem volt előny, nem figyeli (kreditet spórol)

Focinál a múltbeli adatokon (football-data.co.uk) azonnal ellenőriz,
mindhárom piacra (1X2, 2.5 gól, ázsiai hendikep).
Más sportoknál a próbafogadások záróodds-előnye (CLV) dönt.

KREDITSPÓROLÁS: a meccslistát (ingyenes) nézi meg előbb, és csak annál a ligánál
kér oddsot, ahol 48 órán belül van meccs. Egy ligát 6 órán belül nem kér le újra,
kivéve, ha hamarosan meccs kezdődik. A más sportok csak a foci után jönnek.

BIZTONSÁG (szándékosan szigorúbb, mint az 5. változat):
  - odds csak 1.50 és 3.00 között (alacsony odds: kicsi az előny, magas: nagy a szórás)
  - min. 3% előny, de 12% fölött gyanús (elavult odds), kihagyja
  - fogadásonként max. a keret 1%-a, egyszerre max. 10% nyitott
  - meccsenként csak EGY fogadás (nem halmoz kockázatot egy meccsre)
  - vesztés után nincs tétemelés
  - a hendikep/gólszám tipp csak PONTOSAN ugyanarra a vonalra érvényes

TELEGRAM: futásonként legfeljebb 5 tipp, este napi összefoglaló. A tippek
eredményét és CLV-jét magától követi.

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
MODEL_VERSION = 9
START_BANK = 1000.0
MIN_ODDS = 1.50           # ennél kisebb oddsra nem fogad
MAX_ODDS = 3.00           # ennél nagyobb oddsra nem fogad (a szabály: max. 3.0)
MIN_EDGE = 0.03           # min. 3% előny a Pinnacle-ből számolt valós eséllyel szemben
MAX_EDGE = 0.12           # ennél nagyobb "előny" gyanús (elavult odds), kihagyja
KELLY_FRACTION = 0.25
MAX_STAKE_PCT = 0.01      # egy fogadás max. a keret 1%-a
MAX_EXPOSURE = 0.10       # egyszerre max. a keret 10%-a lehet nyitott fogadásban
MIN_CLV = 0.005           # ennyi átlagos záróodds-előny kell az aktiváláshoz
HIST_MIN_BETS = 40        # foci: ennyi múltbeli fogadás kell a döntéshez
LIVE_MIN_BETS = 30        # élő: ennyi mért (próba)fogadás kell a döntéshez
LOOKAHEAD_HOURS = 48      # ennyi órán belül kezdődő eseményekre fogad
VALUE_HOURS = 36          # értéklista: ennyi órán belül kezdődő események
VALUE_MAX_ROWS = 120      # értéklista: legfeljebb ennyi sor
STALE_MINUTES = 90        # ennél régebbi oddsokat nem vesz figyelembe
RUNS_PER_DAY = 3          # a run.yml szerint
DEFAULT_BUDGET = 6        # kredit futásonként, ha még nem tudjuk a keretet
DATA_PATH = "data.json"
EXCLUDED_BOOKS = ("betfair_ex", "matchbook", "smarkets", "pinnacle")
HIST_SEASONS = ["2425", "2526"]   # foci: ezeken ellenőriz
CUR_SEASONS = ["2526", "2627"]    # foci: ezekből zár le (eredmények)

# Melyik piacokat kérje le sportonként. Minden piac 1 kreditbe kerül lekérésenként!
# Ha kevés a kredit, a "h2h"-t ki lehet venni a focinál (a TippmixPro ott ritkán ad elég oddsot).
MARKETS_SOCCER = ["h2h", "totals"]
MARKETS_OTHER = ["h2h"]
MARKETS_TENNIS = ["h2h"]
REFETCH_HOURS = 6         # egy ligát ennyi órán belül nem kér le újra (kivéve, ha hamarosan meccs van)
SOON_HOURS = 8            # ennyi órán belül kezdődő meccsnél mindig frissít (záró odds méréshez)
MK_NAMES = {"h2h": "1X2", "totals": "Gólszám", "spreads": "Hendikep"}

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
# ÁRNYÉKBOT: más szabályokkal csendben "tippel" ugyanazokra a meccsekre, és méri a CLV-t.
# Nem küld Telegram-tippet, nem fogad, nem kér plusz oddsot (a már letöltött adatokat nézi),
# és nem keveredik a fő bot statisztikáival. A CLV a minimum oddsra számolva, mint a tippeknél.
SHADOW = [
    {"id": "alap", "name": "Mostani szabály (viszonyítás)"},
    {"id": "hazai", "name": "Csak hazai győzelem (1X2)", "mks": ["h2h"], "side": "home"},
    {"id": "eselyes", "name": "Csak esélyes (odds 1.50–2.00)", "max_odds": 2.00},
    {"id": "kis_elony", "name": "Kisebb előny (2%-tól)", "min_edge": 0.02},
    {"id": "nagy_elony", "name": "Nagyobb előny (5%-tól)", "min_edge": 0.05},
    {"id": "over25", "name": "Csak 2,5 gól felett", "mks": ["totals"], "side": "Over", "point": 2.5},
]
SHADOW_MIN_N = 10         # ennyi mért tipp alatt az összefoglaló nem nevez meg "legjobbat"
SHADOW_MAX_OPEN = 400     # biztonsági plafon a nyitott árnyéktippekre (data.json mérete)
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


# ---------- piacok, vonalak, kimenetek ----------
def is_soccer(sport):
    return sport.startswith("soccer_")


def markets_for(sport):
    if is_soccer(sport):
        return MARKETS_SOCCER
    if sport.startswith("tennis_"):
        return MARKETS_TENNIS
    return MARKETS_OTHER


def mk_name(sport, mk):
    if mk == "totals" and not (is_soccer(sport) or sport.startswith("icehockey")):
        return "Pontszám"
    return MK_NAMES.get(mk, mk)


def half(x):
    """Igaz, ha x fél vonal (pl. 2.5, -1.5)."""
    return x is not None and abs(x * 2 - round(x * 2)) < 1e-9 and round(x * 2) % 2 != 0


def line_ok(mk, point):
    """Csak olyan vonal, ami a TippmixPro-n is létezik: fél vonal, hendikepnél még a 0."""
    if mk == "h2h":
        return True
    if point is None:
        return False
    if mk == "totals":
        return half(point) and point > 0
    if mk == "spreads":
        return half(point) or abs(point) < 1e-9
    return False


def okey(mk, name, point):
    if mk == "h2h":
        return f"h2h|{name}|"
    return f"{mk}|{name}|{float(point):g}"


def outcome_result(mk, side, point, home, away, hs, as_):
    """'win', 'loss', 'push' (tét visszajár) vagy 'void' (nem értékelhető)."""
    if mk == "h2h":
        if side == "Draw":
            return "win" if hs == as_ else "loss"
        if side == home:
            return "win" if hs > as_ else "loss"
        if side == away:
            return "win" if as_ > hs else "loss"
        return "void"
    if point is None:
        return "void"
    if mk == "totals":
        tot = hs + as_
        if abs(tot - point) < 1e-9:
            return "push"
        if side == "Over":
            return "win" if tot > point else "loss"
        if side == "Under":
            return "win" if tot < point else "loss"
        return "void"
    if mk == "spreads":
        if side == home:
            diff = hs - as_
        elif side == away:
            diff = as_ - hs
        else:
            return "void"
        v = diff + point
        if abs(v) < 1e-9:
            return "push"
        return "win" if v > 0 else "loss"
    return "void"


def tip_label(sport, mk, side, point, home, away):
    """Egyszerű magyar leírás a tippről."""
    if mk == "h2h":
        if side == "Draw":
            return "X – Döntetlen"
        if side == home:
            return f"1 – {side}"
        if side == away:
            return f"2 – {side}"
        return side
    unit = "gól" if (is_soccer(sport) or sport.startswith("icehockey")) else "pont"
    if mk == "totals":
        word = "Több" if side == "Over" else "Kevesebb"
        return f"{word} mint {point:g} {unit} (összesen)"
    if mk == "spreads":
        if not is_soccer(sport):
            return f"{side} {point:+g} hendikeppel"
        if abs(point) < 1e-9:
            return f"{side} – döntetlennél a tét visszajár (hendikep 0)"
        if abs(point + 0.5) < 1e-9:
            return f"{side} nyer (hendikep -0.5)"
        if abs(point - 0.5) < 1e-9:
            return f"{side} nyer vagy döntetlen (hendikep +0.5)"
        if point < 0:
            n = int(-point + 0.5)
            return f"{side} legalább {n} góllal nyer (hendikep {point:+g})"
        n = int(point - 0.5)
        return f"{side} nyer, döntetlen, vagy max. {n} góllal kap ki (hendikep {point:+g})"
    return side


# ---------- football-data (foci múlt + eredmények) ----------
def fd_download(code, season):
    try:
        with urllib.request.urlopen(FD_URL.format(season=season, league=code), timeout=30) as r:
            text = r.read().decode("utf-8", errors="ignore")
        return list(csv.DictReader(io.StringIO(text)))
    except Exception as e:
        print(f"  ! football-data nem elérhető: {code} {season} ({e})")
        return []


def prices(row, cols):
    o = [to_float(row.get(c)) for c in cols]
    return o if all(v and v > 1 for v in o) else None


def hist_rows(r, hg, ag):
    """Egy múltbeli meccsből piaconként egy-egy értékelhető sor."""
    out = {}
    home, away = r["HomeTeam"], r["AwayTeam"]
    pin = prices(r, ("PSH", "PSD", "PSA"))
    mx = prices(r, ("MaxH", "MaxD", "MaxA")) or prices(r, ("BbMxH", "BbMxD", "BbMxA"))
    close = prices(r, ("PSCH", "PSCD", "PSCA"))
    if pin and mx and close:
        sides = [(home, None), ("Draw", None), (away, None)]
        out["h2h"] = {"pin": pin, "mx": mx, "close": close,
                      "res": [outcome_result("h2h", s, p, home, away, hg, ag) for s, p in sides]}
    pin = prices(r, ("P>2.5", "P<2.5"))
    mx = prices(r, ("Max>2.5", "Max<2.5")) or prices(r, ("BbMx>2.5", "BbMx<2.5"))
    close = prices(r, ("PC>2.5", "PC<2.5"))
    if pin and mx and close:
        sides = [("Over", 2.5), ("Under", 2.5)]
        out["totals"] = {"pin": pin, "mx": mx, "close": close,
                         "res": [outcome_result("totals", s, p, home, away, hg, ag) for s, p in sides]}
    ah, ahc = to_float(r.get("AHh")), to_float(r.get("AHCh"))
    pin = prices(r, ("PAHH", "PAHA"))
    mx = prices(r, ("MaxAHH", "MaxAHA")) or prices(r, ("BbMxAHH", "BbMxAHA"))
    close = prices(r, ("PCAHH", "PCAHA"))
    if pin and mx and close and line_ok("spreads", ah) and ahc is not None and abs(ah - ahc) < 1e-9:
        sides = [(home, ah), (away, -ah)]
        out["spreads"] = {"pin": pin, "mx": mx, "close": close,
                          "res": [outcome_result("spreads", s, p, home, away, hg, ag) for s, p in sides]}
    return out


def load_soccer():
    """Ligánként és piaconként a múltbeli meccsek + a friss eredmények."""
    hist, results = {}, {}
    for key, (code, _) in SOCCER.items():
        hist[key], results[key] = {"h2h": [], "totals": [], "spreads": []}, []
        for season in sorted(set(HIST_SEASONS + CUR_SEASONS)):
            for r in fd_download(code, season):
                d = parse_date(r.get("Date", ""))
                hg, ag = to_float(r.get("FTHG")), to_float(r.get("FTAG"))
                if d is None or hg is None or ag is None or not r.get("HomeTeam"):
                    continue
                hg, ag = int(hg), int(ag)
                if season in HIST_SEASONS:
                    for mk, row in hist_rows(r, hg, ag).items():
                        hist[key][mk].append(row)
                if season in CUR_SEASONS:
                    results[key].append({"date": d, "home": r["HomeTeam"], "away": r["AwayTeam"],
                                         "hg": hg, "ag": ag})
        print(f"{SOCCER[key][1]}: múlt " + ", ".join(f"{MK_NAMES[k]} {len(v)}" for k, v in hist[key].items())
              + f"; {len(results[key])} eredmény")
    return hist, results


def hist_eval(rows):
    """Ugyanazzal a szabállyal 'fogad' a múltban, és méri a záróodds-előnyt."""
    n = wins = 0
    flat = clv = 0.0
    for m in rows:
        p = fair_probs(m["pin"])
        pc = fair_probs(m["close"])
        best = None
        for i in range(len(p)):
            price = m["mx"][i]
            if not (MIN_ODDS <= price <= MAX_ODDS):
                continue
            edge = price * p[i] - 1
            if MIN_EDGE <= edge <= MAX_EDGE and (best is None or edge > best[1]):
                best = (i, edge)
        if not best:
            continue
        i = best[0]
        res = m["res"][i]
        n += 1
        if res == "win":
            wins += 1
            flat += m["mx"][i] - 1
        elif res == "loss":
            flat -= 1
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
    return max(0, min(30, rem // runs_left)) if rem > 5 else 0


def event_offer(ev, now):
    """Kimenetenként (piac + oldal + vonal) a Pinnacle-ből számolt valós esély
    és a legjobb elérhető ár egy másik irodánál."""
    pin_mk, best = {}, {}
    home, away = ev.get("home_team", ""), ev.get("away_team", "")
    for bk in ev.get("bookmakers", []):
        last = parse_iso(bk.get("last_update", "")) or now
        if (now - last).total_seconds() > STALE_MINUTES * 60:
            continue
        is_pin = bk.get("key") == "pinnacle"
        if not is_pin and any(x in bk.get("key", "") for x in EXCLUDED_BOOKS):
            continue
        for mk in bk.get("markets", []):
            mkey = mk.get("key")
            if mkey not in MK_NAMES:
                continue
            outs = []
            for o in mk.get("outcomes", []):
                pr, nm = o.get("price"), o.get("name")
                pt = to_float(o.get("point")) if mkey != "h2h" else None
                if not isinstance(pr, (int, float)) or pr <= 1 or not nm or not line_ok(mkey, pt):
                    continue
                outs.append((nm, pt, pr))
            if is_pin:
                pin_mk[mkey] = outs
            else:
                for nm, pt, pr in outs:
                    k = okey(mkey, nm, pt)
                    if pr > best.get(k, (0, ""))[0]:
                        best[k] = (pr, bk.get("title", bk.get("key", "")))
    fp, info = {}, {}
    # 1X2: mindhárom kimenet együtt
    outs = pin_mk.get("h2h", [])
    if len(outs) >= 2:
        for (nm, pt, _), p in zip(outs, fair_probs([o[2] for o in outs])):
            k = okey("h2h", nm, None)
            fp[k], info[k] = p, ("h2h", nm, None)
    # gólszám: Over/Under párok ugyanazon a vonalon
    tot = {}
    for nm, pt, pr in pin_mk.get("totals", []):
        tot.setdefault(pt, {})[nm] = pr
    for pt, d in tot.items():
        if "Over" in d and "Under" in d:
            po, pu = fair_probs([d["Over"], d["Under"]])
            for nm, p in (("Over", po), ("Under", pu)):
                k = okey("totals", nm, pt)
                fp[k], info[k] = p, ("totals", nm, pt)
    # hendikep: hazai X és vendég -X párok
    sp = {(nm, pt): pr for nm, pt, pr in pin_mk.get("spreads", [])}
    for (nm, pt), pr in sp.items():
        if nm != home or (away, -pt) not in sp:
            continue
        ph, pa = fair_probs([pr, sp[(away, -pt)]])
        for side, p, point in ((home, ph, pt), (away, pa, -pt)):
            k = okey("spreads", side, point)
            fp[k], info[k] = p, ("spreads", side, point)
    if not fp:
        return None
    return fp, info, best


# ---------- állapot ----------
def fresh_state():
    return {"model": MODEL_VERSION, "start_bank": START_BANK, "cash": START_BANK,
            "open_bets": [], "settled": [], "history": [], "markets": {},
            "rr": 0, "notes": []}


def migrate_v8(s):
    """Az 5. változat (model 8) adatai megmaradnak: minden régi piac az 1X2 lesz."""
    s["markets"] = {f"{k}|h2h": dict(v, name=f"{v.get('name', k)} – 1X2")
                    for k, v in s.get("markets", {}).items()}
    for b in s.get("open_bets", []) + s.get("settled", []):
        b.setdefault("mk", "h2h")
        b.setdefault("point", None)
        b["mkey"] = f"{b['sport']}|h2h"
        b.setdefault("tip", tip_label(b["sport"], "h2h", b["pick"], None, b["home"], b["away"]))
    for h in s.get("close_hist", {}).values():
        h.setdefault("mk", "h2h")
        h.setdefault("point", None)
        h.setdefault("tip", tip_label(h["sport"], "h2h", h["pick"], None, h["home"], h["away"]))
    s["close_hist"] = {f"{k.split('|', 1)[0]}|{okey('h2h', v['pick'], None)}": v
                       for k, v in s.get("close_hist", {}).items()}
    s["value_list"] = []
    s["model"] = MODEL_VERSION
    print("Az 5. változat adatai átvéve (fogadások, tippek, bankroll megmaradt).")
    return s


def load_state():
    if os.path.exists(DATA_PATH):
        try:
            with open(DATA_PATH, encoding="utf-8") as f:
                s = json.load(f)
            if s.get("model") == 8:
                s = migrate_v8(s)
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
    m = state["markets"].get(bet["mkey"])
    if not m:
        return
    m["live_clv"] += new - old
    if first:
        m["live_n"] += 1
    if not bet["paper"]:
        m["real_clv"] += new - old
        if first:
            m["real_n"] += 1


def process_events(state, sport, events, now, cands, mks):
    by_id = {b["event"]: b for b in state["open_bets"] if b["sport"] == sport}
    hist = state.setdefault("close_hist", {})
    for ev in events:
        kick = parse_iso(ev.get("commence_time", ""))
        if not kick:
            continue
        state["_seen"] = state.get("_seen", 0) + 1
        offer = event_offer(ev, now)
        if not offer:
            continue
        state["_pin"] = state.get("_pin", 0) + 1
        fp, info, best = offer
        fp = {k: p for k, p in fp.items() if info[k][0] in mks}
        home, away = ev.get("home_team", ""), ev.get("away_team", "")
        eid = ev.get("id")
        hours = round((kick - now).total_seconds() / 3600, 1)
        if kick > now:
            # a már listázott tippek záró valós oddsa: a kezdés előtti utolsó Pinnacle-ár
            for k, p in fp.items():
                hh = hist.get(f"{eid}|{k}")
                if hh:
                    hh["close_fair"] = round(1 / p, 2)
                    hh["hours_before"] = hours
        # értéklista: minimum odds a TippmixPro / Vegas.hu összevetéshez
        if now < kick < now + timedelta(hours=VALUE_HOURS):
            for k, p in fp.items():
                need = (1 + MIN_EDGE) / p
                if not (MIN_ODDS <= need <= MAX_ODDS):
                    continue
                mk, side, point = info[k]
                mname = state["markets"].get(f"{sport}|{mk}", {}).get("name", sport)
                row = {"sport": sport, "market": mname, "mk": mk,
                       "commence": kick.strftime("%Y-%m-%dT%H:%MZ"), "home": home, "away": away,
                       "pick": side, "point": point,
                       "tip": tip_label(sport, mk, side, point, home, away)}
                hk = f"{eid}|{k}"
                if hk not in hist:
                    hist[hk] = dict(row, first_fair=round(1 / p, 2), min_odds=round(need, 2),
                                    close_fair=round(1 / p, 2), hours_before=hours)
                state["_value"].append(dict(row, fair=round(1 / p, 2), min_odds=round(need, 2)))
        # záróodds-előny frissítése a már megkötött fogadásra
        bet = by_id.get(eid)
        if bet and kick > now:
            k = okey(bet.get("mk", "h2h"), bet["pick"], bet.get("point"))
            if k in fp:
                record_clv(state, bet, fp[k])
        # árnyékbot: ugyanazokból az adatokból, plusz lekérés nélkül
        shadow_event(state, sport, ev, kick, now, fp, info, best)
        # meccsenként csak egy fogadás
        if bet or not (now < kick < now + timedelta(hours=LOOKAHEAD_HOURS)):
            continue
        pick = None
        for k, p in fp.items():
            if k not in best:
                continue
            price, book = best[k]
            if not (MIN_ODDS <= price <= MAX_ODDS):
                continue
            edge = price * p - 1
            if MIN_EDGE <= edge <= MAX_EDGE and (pick is None or edge > pick[0]):
                pick = (edge, info[k], price, book, p)
        if pick:
            cands.append((pick, sport, ev, kick))


# ---------- árnyékbot ----------
def shadow_state(state):
    sh = state.setdefault("shadow", {})
    sh.setdefault("open", [])
    sh.setdefault("stats", {})
    return sh


def shadow_event(state, sport, ev, kick, now, fp, info, best):
    """Frissíti a meglévő árnyéktippek záró esélyét, és stratégiánként legfeljebb egy
    új árnyéktippet rögzít a meccsre. Semmit nem küld és nem fogad."""
    sh = shadow_state(state)
    eid = ev.get("id")
    mine = {}
    for t in sh["open"]:
        if t["event"] == eid:
            mine[t["sid"]] = t
            if kick > now:
                k = okey(t["mk"], t["pick"], t["point"])
                if k in fp:
                    t["p_close"] = round(fp[k], 4)
    if not (now < kick < now + timedelta(hours=LOOKAHEAD_HOURS)):
        return
    home = ev.get("home_team", "")
    for st in SHADOW:
        if st["id"] in mine or len(sh["open"]) >= SHADOW_MAX_OPEN:
            continue
        lo, hi = st.get("min_odds", MIN_ODDS), st.get("max_odds", MAX_ODDS)
        e_lo, e_hi = st.get("min_edge", MIN_EDGE), st.get("max_edge", MAX_EDGE)
        pick = None
        for k, p in fp.items():
            if k not in best:
                continue
            mk, side, point = info[k]
            if st.get("mks") and mk not in st["mks"]:
                continue
            if st.get("side") == "home" and side != home:
                continue
            if st.get("side") not in (None, "home") and side != st["side"]:
                continue
            if st.get("point") is not None and (point is None or abs(float(point) - st["point"]) > 1e-9):
                continue
            price = best[k][0]
            if not (lo <= price <= hi):
                continue
            edge = price * p - 1
            if e_lo <= edge <= e_hi and (pick is None or edge > pick[0]):
                pick = (edge, mk, side, point, price, p)
        if not pick:
            continue
        edge, mk, side, point, price, p = pick
        sh["open"].append({"sid": st["id"], "event": eid, "sport": sport, "mk": mk,
                           "pick": side, "point": point,
                           "commence": kick.strftime("%Y-%m-%dT%H:%MZ"),
                           "odds": round(price, 2), "min_odds": round((1 + e_lo) / p, 2),
                           "p_open": round(p, 4), "p_close": None})


def shadow_close(state, now):
    """A már elkezdődött meccsek árnyéktippjeit beszámítja (CLV), majd törli őket,
    és elkészíti a weboldalnak szóló összesítést."""
    sh = shadow_state(state)
    still = []
    for t in sh["open"]:
        kick = parse_iso(t["commence"])
        if kick and kick > now:
            still.append(t)
            continue
        s = sh["stats"].setdefault(t["sid"], {"n": 0, "clv": 0.0, "clv_mkt": 0.0, "lost": 0})
        if t.get("p_close"):
            s["n"] += 1
            s["clv"] += t["min_odds"] * t["p_close"] - 1
            s["clv_mkt"] += t["odds"] * t["p_close"] - 1
        else:
            s["lost"] += 1   # a kezdés előtt nem volt második mérés, nem értékelhető
    sh["open"] = still
    rows = []
    for st in SHADOW:
        s = sh["stats"].setdefault(st["id"], {"n": 0, "clv": 0.0, "clv_mkt": 0.0, "lost": 0})
        s["clv"], s["clv_mkt"] = round(s["clv"], 4), round(s["clv_mkt"], 4)
        n = s["n"]
        rows.append({"id": st["id"], "name": st["name"], "n": n,
                     "clv": round(s["clv"] / n, 4) if n else None,
                     "clv_mkt": round(s["clv_mkt"] / n, 4) if n else None,
                     "open": sum(1 for t in still if t["sid"] == st["id"]), "lost": s["lost"]})
    sh["summary"] = rows


def shadow_line(state):
    """Egyetlen sor a napi összefoglalóhoz."""
    rows = state.get("shadow", {}).get("summary") or []
    if not rows:
        return ""
    base = next((r for r in rows if r["id"] == "alap"), None)
    ready = [r for r in rows if r["id"] != "alap" and r["n"] >= SHADOW_MIN_N]
    if not ready:
        return f"🕶 Árnyékteszt (nem tipp): még gyűjt ({sum(r['n'] for r in rows)} mért)"
    top = max(ready, key=lambda r: r["clv"])
    txt = f"🕶 Árnyékteszt (nem tipp): legjobb: {top['name']} {top['clv'] * 100:+.1f}% ({top['n']})"
    if base and base["n"]:
        txt += f" · mostani: {base['clv'] * 100:+.1f}% ({base['n']})"
    return txt


def place(state, cands):
    equity = state["cash"] + sum(b["stake"] for b in state["open_bets"] if not b["paper"])
    exposure = sum(b["stake"] for b in state["open_bets"] if not b["paper"])
    placed = paper = skipped = 0
    for (edge, (mk, side, point), price, book, p), sport, ev, kick in sorted(cands, key=lambda c: -c[0][0]):
        mkey = f"{sport}|{mk}"
        m = state["markets"].get(mkey)
        if not m or m["status"] == "KIZÁRVA":
            continue
        is_paper = m["status"] != "AKTÍV"
        stake = round(stake_for(equity, p, price), 2)
        if stake < 0.5:
            continue
        if not is_paper and exposure + stake > MAX_EXPOSURE * equity:
            skipped += 1
            continue
        home, away = ev.get("home_team", ""), ev.get("away_team", "")
        bet = {"event": ev["id"], "sport": sport, "mk": mk, "mkey": mkey, "market": m["name"],
               "commence": kick.strftime("%Y-%m-%dT%H:%MZ"), "date": kick.strftime("%Y-%m-%d"),
               "home": home, "away": away, "pick": side, "point": point,
               "tip": tip_label(sport, mk, side, point, home, away),
               "odds": round(price, 2), "book": book, "p_open": round(p, 4),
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


def finish(state, bet, res, score):
    """res: 'win', 'loss', 'push' (tét visszajár) vagy 'void' (érvénytelen)."""
    if res in ("push", "void"):
        result, profit = ("visszajár" if res == "push" else "érvénytelen"), 0.0
        if not bet["paper"]:
            state["cash"] += bet["stake"]
    else:
        won = res == "win"
        result = "nyert" if won else "vesztett"
        profit = bet["stake"] * (bet["odds"] - 1) if won else -bet["stake"]
        if not bet["paper"] and won:
            state["cash"] += bet["stake"] * bet["odds"]
    bet.update({"result": result, "profit": round(profit, 2), "score": score})
    state["settled"].append(bet)
    if bet.get("tip_sent"):
        state.setdefault("_done", []).append(bet)


def settle_bet(state, b, hs, as_):
    res = outcome_result(b.get("mk", "h2h"), b["pick"], b.get("point"), b["home"], b["away"], hs, as_)
    finish(state, b, res, f"{int(hs)}-{int(as_)}")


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
            settle_bet(state, b, found["hg"], found["ag"])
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
            done[ev["id"]] = {s.get("name"): to_float(s.get("score")) for s in ev["scores"]}
    still = []
    for b in state["open_bets"]:
        sc = done.get(b["event"]) if b["sport"] == sport else None
        if sc and b["home"] in sc and b["away"] in sc and None not in (sc[b["home"]], sc[b["away"]]):
            settle_bet(state, b, sc[b["home"]], sc[b["away"]])
        else:
            still.append(b)
    state["open_bets"] = still


def void_old(state, now):
    still = []
    for b in state["open_bets"]:
        kick = parse_iso(b["commence"])
        if kick and now - kick > timedelta(days=5):
            finish(state, b, "void", "-")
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
    mk = b.get("mk", "h2h")
    tip = b.get("tip") or tip_label(b["sport"], mk, b["pick"], b.get("point"), b["home"], b["away"])
    search = b["away"] if b["pick"] == b["away"] else b["home"]
    warn = ""
    if mk != "h2h":
        warn = ("⚠️ Csak ha a TippmixPro-n <b>pontosan ez a vonal</b> van "
                f"({h(format(b['point'], '+g') if mk == 'spreads' else format(b['point'], 'g'))}). "
                "Más vonalra ez a minimum odds nem érvényes!\n")
    return (f"🎯 <b>{h(b['market'])}</b> · {h(local)}\n"
            f"{h(b['home'])} – {h(b['away'])}\n"
            f"Tipp: <b>{h(tip)}</b>\n"
            f"Csak ha az odds legalább: <b>{b['tip_odds']:.2f}</b>\n"
            f"{warn}"
            f"Tét: a kereted <b>1%</b>-a\n\n"
            f"🔎 Keresd (koppints a másoláshoz): <code>{h(search)}</code>\n"
            f"👉 <a href=\"{TIPPMIX_URL}\">TippmixPro megnyitása</a>")


def result_text(b):
    tip = b.get("tip") or tip_label(b["sport"], b.get("mk", "h2h"), b["pick"], b.get("point"), b["home"], b["away"])
    icon = {"nyert": "✅", "vesztett": "❌"}.get(b["result"], "↩️")
    return (f"{icon} <b>Eredmény: {h(b['result'].upper())}</b>\n"
            f"{h(b['home'])} – {h(b['away'])}: <b>{h(b.get('score') or '-')}</b>\n"
            f"Tipp volt: {h(tip)} (min. odds {b['tip_odds']:.2f})")


def tip_stats(state):
    bets = [b for b in state["open_bets"] + state["settled"] if b.get("tip_sent")]
    measured = [b for b in bets if b.get("p_close")]
    clvs = [b["tip_odds"] * b["p_close"] - 1 for b in measured]
    done = [b for b in bets if b.get("result") in ("nyert", "vesztett")]
    profit = sum((b["tip_odds"] - 1) if b["result"] == "nyert" else -1 for b in done)
    avg = sum(clvs) / len(clvs) if clvs else None
    go = len(clvs) >= GO_LIVE_MIN_TIPS and avg is not None and avg >= GO_LIVE_MIN_CLV
    by_mk = {}
    for b in measured:
        d = by_mk.setdefault(MK_NAMES.get(b.get("mk", "h2h"), "?"), [0, 0.0])
        d[0] += 1
        d[1] += b["tip_odds"] * b["p_close"] - 1
    return {"sent": len(bets), "measured": len(clvs), "clv": round(avg, 4) if avg is not None else None,
            "settled": len(done), "wins": sum(1 for b in done if b["result"] == "nyert"),
            "roi": round(profit / len(done), 4) if done else None, "go_live": go,
            "by_market": {k: {"n": n, "clv": round(c / n, 4)} for k, (n, c) in by_mk.items()}}


def telegram(state, now):
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    new = state.pop("_new", [])
    done = state.pop("_done", [])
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
    for b in done:
        tg_send(state, token, chat, result_text(b))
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
        per = " · ".join(f"{k}: {v['clv'] * 100:+.1f}% ({v['n']})" for k, v in st["by_market"].items())
        tg_send(state, token, chat,
                "📊 <b>Napi összefoglaló</b>\n"
                f"Küldött tippek: {st['sent']} · lezárt: {st['settled']} (nyert: {st['wins']})\n"
                f"ROI (a minimum oddsra számolva): {roi}\n"
                f"Átlagos CLV: {clv} ({st['measured']} mért)\n"
                + (f"Piaconként: {h(per)}\n" if per else "")
                + f"Átállás valódi pénzre: {status}"
                + (f"\n{h(shadow_line(state))}" if shadow_line(state) else "")
                + (f"\n{url}" if url else ""))


# ---------- futás ----------
def main():
    now = utcnow()
    state = load_state()
    state["notes"] = []

    # 1) foci: múltbeli ellenőrzés piaconként + eredmények
    hist, results = load_soccer()
    for key, (code, name) in SOCCER.items():
        for mk in markets_for(key):
            m = market(state, f"{key}|{mk}", f"{name} – {mk_name(key, mk)}")
            if hist.get(key, {}).get(mk):
                m["hist"] = hist_eval(hist[key][mk])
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
            for mk in markets_for(k):
                market(state, f"{k}|{mk}", f"{title} – {mk_name(k, mk)}")["available"] = True
        update_statuses(state)

        def sport_mks(sport):
            """A sport lekérendő piacai: a KIZÁRVA piacokat nem kérjük le (kreditet spórol)."""
            return [mk for mk in markets_for(sport)
                    if state["markets"].get(f"{sport}|{mk}", {}).get("status") != "KIZÁRVA"
                    and state["markets"].get(f"{sport}|{mk}", {}).get("available")]

        budget = run_budget(state, now)
        spent = 0
        # 3) eredmények a nem foci (vagy nem párosítható) fogadásokhoz
        due = sorted({b["sport"] for b in state["open_bets"]
                      if parse_iso(b["commence"]) and parse_iso(b["commence"]) < now - timedelta(hours=4)
                      and (b["sport"] not in SOCCER or b.get("tip_sent")
                           or parse_iso(b["commence"]) < now - timedelta(days=2))})
        for sport in due:
            if spent + 2 > budget:
                break
            settle_with_scores(state, api, sport, now)
            spent += 2

        # 4) melyik sportokat kérjük le: előbb ahol hamarosan kezdődő fogadásunk van,
        #    aztán ahol van aktív piac, végül a próbák (körbe-körbe)
        soon = [b["sport"] for b in state["open_bets"]
                if parse_iso(b["commence"]) and now < parse_iso(b["commence"]) < now + timedelta(hours=SOON_HOURS)]
        soon += [x["sport"] for x in state.get("close_hist", {}).values()
                 if parse_iso(x["commence"]) and now < parse_iso(x["commence"]) < now + timedelta(hours=SOON_HOURS)]
        sports = sorted({k.split("|")[0] for k in state["markets"]})
        active = [s for s in sports if any(state["markets"].get(f"{s}|{mk}", {}).get("status") == "AKTÍV"
                                           for mk in sport_mks(s))]
        # próbák: előbb a foci, a többi sport csak ha marad kredit
        trial = [s for s in sports if s not in active and sport_mks(s) and is_soccer(s)]
        trial_other = [s for s in sports if s not in active and sport_mks(s) and not is_soccer(s)]
        if trial:
            r = state.get("rr", 0) % len(trial)
            trial = trial[r:] + trial[:r]
        order = []
        for k in soon + active + trial + trial_other:
            if k not in order and sport_mks(k):
                order.append(k)
        cands, fetched = [], []
        state["_value"] = []
        last_fetch = state.setdefault("last_fetch", {})
        skipped_empty = skipped_recent = 0
        for sport in order:
            mks = sport_mks(sport)
            cost = len(mks)
            if spent + cost > budget:
                continue
            if sport not in soon:
                # nemrég már megnéztük, és nincs közeli meccs: most kihagyjuk (kreditet spórol)
                lf = parse_iso(last_fetch.get(sport, ""))
                if lf and now - lf < timedelta(hours=REFETCH_HOURS):
                    skipped_recent += 1
                    continue
                # INGYENES ellenőrzés: van-e egyáltalán meccs a következő napokban?
                try:
                    evs = api.get(f"/sports/{sport}/events",
                                  commenceTimeFrom=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                  commenceTimeTo=(now + timedelta(hours=LOOKAHEAD_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ"))
                    if not evs:
                        skipped_empty += 1
                        continue
                except Exception:
                    pass  # ha nem sikerül, a biztonság kedvéért lekérjük az oddsokat
            try:
                events = api.get(f"/sports/{sport}/odds/", regions="eu", markets=",".join(mks),
                                 oddsFormat="decimal")
            except Exception as e:
                state["notes"].append(f"Odds-lekérés sikertelen ({sport}): {e}")
                spent += cost
                continue
            spent += cost
            fetched.append(sport)
            last_fetch[sport] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            process_events(state, sport, events, now, cands, mks)
        state["rr"] = state.get("rr", 0) + max(1, len([k for k in fetched if k in trial]))
        if skipped_empty or skipped_recent:
            state["notes"].append(f"Kreditspórolás: {skipped_empty} liga kihagyva, mert nincs meccse 48 órán belül; "
                                  f"{skipped_recent} kihagyva, mert {REFETCH_HOURS} órán belül már megnézte.")
        update_statuses(state)
        place(state, cands)
        # értéklista: a most lekért sportok friss sorai + a többi még érvényes sorai
        keep = [v for v in state.get("value_list", [])
                if v["sport"] not in fetched and parse_iso(v["commence"]) and parse_iso(v["commence"]) > now]
        vl = sorted(keep + state.pop("_value", []), key=lambda v: (v["commence"], v["market"]))
        state["value_list"] = vl[:VALUE_MAX_ROWS]
        state["value_updated"] = now.strftime("%Y-%m-%d %H:%M UTC")
        ch = state.get("close_hist", {})
        for k in [k for k, x in ch.items()
                  if not parse_iso(x["commence"]) or now - parse_iso(x["commence"]) > timedelta(days=CLOSE_KEEP_DAYS)]:
            del ch[k]
        started = [x for x in ch.values() if parse_iso(x["commence"]) <= now]
        state["closing_list"] = sorted(started, key=lambda x: x["commence"], reverse=True)[:150]
        seen, pin = state.pop("_seen", 0), state.pop("_pin", 0)
        if seen and not pin:
            state["notes"].append(f"Figyelem: {seen} eseményből egyiknél sem volt friss Pinnacle-odds, "
                                  "így nem lehetett értékelni.")
        state["notes"].insert(0, f"Ebben a futásban {len(fetched)} sportot/ligát nézett meg "
                                 f"(keret: {budget} kredit, elhasznált: {spent}, maradt a hónapra: "
                                 f"{state.get('api_remaining', '?')}).")

    void_old(state, now)
    update_statuses(state)
    shadow_close(state, now)
    telegram(state, now)
    state.pop("_value", None)
    state["settled"] = state["settled"][-1000:]
    state["notes"] = list(dict.fromkeys(state["notes"]))[:15]
    state["cash"] = round(state["cash"], 2)
    equity = round(state["cash"] + sum(b["stake"] for b in state["open_bets"] if not b["paper"]), 2)
    state["updated"] = now.strftime("%Y-%m-%d %H:%M UTC")
    state["start_bank"] = START_BANK
    state["equity"] = equity
    state["history"].append({"t": now.strftime("%m-%d %H:%M"), "equity": equity})
    state["history"] = state["history"][-1500:]
    state["rules"] = {"min_odds": MIN_ODDS, "max_odds": MAX_ODDS, "min_edge": MIN_EDGE}
    save_state(state)
    act = [m["name"] for m in state["markets"].values() if m["status"] == "AKTÍV"]
    print(f"Kész. Érték: {equity:.2f}. Aktív piacok: {', '.join(act) or 'nincs'}")


if __name__ == "__main__":
    main()
