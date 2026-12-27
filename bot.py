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

MÁSODIK FORRÁS (OddsPapi, ingyenes, havi 250 hívás): más bajnokságok és sportok
(röplabda, kézilabda, kosárlabda elöl; jégkorong, kisebb focibajnokságok), Pinnacle +
bet365 + Altenar oddsokkal (a Vegas.hu szolgáltatója az Altenar). A záró Pinnacle-oddsot a meccs után
ingyen lekéri (historical-odds), így minden tipp CLV-je pontosan mérhető.
A havi keretet magától osztja be (OP_MONTHLY), sosem lépi túl.

HARMADIK FORRÁS (PinnFeed, ingyenes, napi 1000 hívás, foci + tenisz): csak Pinnacle-árak.
Ebből (1) a már futó tippek kezdés előtti Pinnacle-esélyét frissíti Odds API-kredit nélkül
(pontosabb CLV, és a kredit új ligákra marad), (2) az értéklistára felteszi azokat a
foci- és teniszmeccseket, amelyeket a bot más forrásból nem lát (minimum oddsszal).

NEGYEDIK FORRÁS (PinnOdds + MoviOdds, ingyenes): egy hívással egy egész sportág. A PinnOdds a
Pinnacle árait és a záró oddsokat adja (napi 100 hívás), a MoviOdds a bet365 oddsait és a
végeredményeket (havi 5000 hívás). A két lista meccseit név és kezdés szerint párosítja.

TELEGRAM: a teszt alatt (WEEKLY_ONLY = True) csak heti 1 jelentés megy, hétfőn 9:00-kor
(magyar idő), a heti.yml indítja: python3 bot.py --heti. A tippeket (futásonként legfeljebb 5)
üzenet nélkül is feljegyzi, és az eredményüket, CLV-jüket magától követi.

Csak a Python alapkönyvtárát használja. Kimenet: data.json.
"""
import calendar
import csv
import difflib
import io
import itertools
import json
import math
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone

# ---------------- BEÁLLÍTÁSOK ----------------
MODEL_VERSION = 9
START_BANK = 50000.0      # virtuális induló tőke, Ft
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
VALUE_MAX_ROWS = 500      # értéklista: legfeljebb ennyi sor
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
MARKETS_OP = {            # OddsPapi: ezeknél az összpont/hendikep piac is jó volt a mérésben (2026-12-27)
    "volleyball": ["h2h", "spreads"], "handball": ["h2h", "totals", "spreads"],
    "basketball": ["h2h", "totals", "spreads"]}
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
WEEKLY_ONLY = True        # teszt alatt: csak a heti jelentés megy Telegramra (False: tippek + napi összefoglaló is)
WEEKLY_HOUR = 9           # heti jelentés: hétfőn ennyi órakor, magyar idő szerint
WEEKLY_PATH = "heti.json" # melyik hét jelentése ment már ki (külön fájl, hogy ne ütközzön a data.json-nal)
SUMMARY_HOUR_UTC = 19     # napi összefoglaló a 19:00 UTC-s futásnál (csak ha WEEKLY_ONLY = False)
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
    {"id": "terem", "name": "Csak röplabda, kézilabda, kosár", "kinds": ["volleyball", "handball", "basketball"]},
    {"id": "altenar", "name": "Csak Vegas.hu-szerű oddsok (Altenar)", "book": "sportaza"},
]
SHADOW_MIN_N = 10         # ennyi mért tipp alatt az összefoglaló nem nevez meg "legjobbat"
SHADOW_MAX_OPEN = 800     # biztonsági plafon a nyitott árnyéktippekre (data.json mérete)
# 50 000 FT-OS TESZT: minden stratégia (a fenti szabályok és a mixek) külön, virtuális tárcával játszik.
# Tárcánként a szokásos szabályok élnek: szelvényenként 1% tét, max. 10% nyitott, max. 3.0 (össz)odds,
# egy meccs egyszerre csak egy szelvényen. Az elszámolás a minimum oddsra megy, mint a tippeknél.
# MIX = kötés: csak UGYANANNÁL az irodánál elérhető lábakból, különböző meccsekről.
MIXES = [
    {"id": "mix2", "name": "Dupla mix (2 meccs)", "legs": 2, "min_leg": 1.20, "max_leg": 2.50,
     "leg_edge": 0.01, "min_edge": MIN_EDGE},
    {"id": "mix3", "name": "Hármas mix (3 meccs)", "legs": 3, "min_leg": 1.15, "max_leg": 2.00,
     "leg_edge": 0.005, "min_edge": MIN_EDGE},
    {"id": "mix_es", "name": "Esélyes mix (2 nagy esélyes)", "legs": 2, "min_leg": 1.15, "max_leg": 1.70,
     "min_p": 0.60, "leg_edge": 0.0, "min_edge": 0.01},
]
MIX_PER_RUN = 3           # mix-tárcánként legfeljebb ennyi új szelvény futásonként
MIX_POOL = 30             # irodánként legfeljebb ennyi (a legjobb) láb kombinálása
WALLET_CREDITS = 4        # ennyi Odds API-kredit mehet futásonként pluszban a tárcák eredményeire
WALLET_OP_CALLS = 3       # ennyi OddsPapi-hívás mehet futásonként a tárcák eredményeire
WALLET_KEEP = 300         # tárcánként ennyi lezárt szelvényt őriz meg
# Visszamenőleg: a teszt indulása (2026-12-23) előtt már lezárt tippek és árnyéktippek, a bot akkori
# mentéseiből. (kezdés, sport, hazai, vendég, tipp, irodai odds, nyitó esély, záró esély, eredmény, végeredmény, tárcák)
# Mix nem lett volna: bármely két tipp összodds-a 3.0 fölött van.
RETRO = [
    ("2026-12-19T17:45Z", "soccer_netherlands_eredivisie", "Fortuna Sittard", "Sparta Rotterdam",
     "Sparta Rotterdam", 2.75, 0.3760, 0.3607, "win", "1-2", ("alap", "kis_elony")),
    ("2026-12-20T11:30Z", "soccer_italy_serie_a", "Fiorentina", "Bologna",
     "Fiorentina", 2.32, 0.4453, 0.4494, "loss", "1-3", ("alap", "kis_elony", "hazai")),
    ("2026-12-20T13:30Z", "soccer_netherlands_eredivisie", "Feyenoord", "FC Twente Enschede",
     "Feyenoord", 2.20, 0.4723, 0.4750, "loss", "1-4", ("alap", "kis_elony", "hazai")),
    ("2026-12-20T19:45Z", "soccer_italy_serie_a", "Atalanta BC", "Napoli",
     "Atalanta BC", 2.64, 0.3913, 0.3740, "loss", "2-2", ("alap", "kis_elony", "hazai")),
    ("2026-12-21T20:00Z", "soccer_spain_la_liga", "Athletic Bilbao", "Real Betis",
     "Athletic Bilbao", 2.01, 0.5077, 0.5045, "win", "2-1", ("kis_elony",)),
    ("2026-12-21T23:05Z", "basketball_op_1680", "Boca Juniors", "Ferro Carril Oeste",
     "Ferro Carril Oeste", 2.70, 0.3850, 0.3475, "win", "-", ("alap", "kis_elony")),
    ("2026-12-22T01:10Z", "basketball_nba", "New Orleans Pelicans", "Memphis Grizzlies",
     "New Orleans Pelicans", 2.65, 0.3854, None, "loss", "90-102", ("kis_elony",)),
    ("2026-12-22T19:00Z", "basketball_op_1189", "Beliers de Kemper - UJAP 1984", "Asc Denain Voltaire Ph",
     "Asc Denain Voltaire Ph", 1.80, 0.5689, None, "loss", "75-74", ("kis_elony",)),
]
# MÁSODIK FORRÁS: OddsPapi (ingyenes csomag: havi 250 hívás). A kulcs: ODDSPAPI_KEY titok.
# Csak olyan bajnokságok, amelyeket a The Odds API-ból NEM kérünk le (így nincs dupla tipp).
OP_MONTHLY = 250          # havi hívás-keret
OP_RESERVE = 10           # ennyit mindig félretesz (biztonsági tartalék)
OP_START_USED = {"2026-12": 45}   # ebben a hónapban a felderítő futások már ennyit elhasználtak
OP_EXTRA_USED = {"2026-12": 46}   # a felderítő mérések ennyi hívást használtak a bot számlálóján felül
OP_SOFT_BOOK = "bet365"   # ehhez az irodához hasonlít (a TippmixPro oddsait nem látjuk)
OP_ALT_BOOK = "sportaza"  # Altenar-oddsú iroda: a Vegas.hu szolgáltatója is az Altenar (az egyezés nincs ellenőrizve)
OP_ALT_NAME = "Altenar (Vegas.hu-szerű)"
OP_ODDS_CALLS = 3         # délben és este ennyi hívást félretesz az új oddsokra; reggel az eredmények az elsők
OP_REFETCH_HOURS = 8      # egy csoportot ennyi órán belül nem kér le újra
OP_EMPTY_HOURS = 72       # ha egy csoportban nincs meccs (pl. téli szünet), ennyi ideig pihen
OP_CLOSE_PER_RUN = 25     # záró odds lekérése (ingyenes, de lassú: 3 mp/hívás) futásonként
# "w": fontosság. A 2026-12-27-i mérés (kb. 1700 lezárt meccs, 11 sportág) szerint a röplabda, a kosár és a
# kézilabda adta a legtöbb és legjobb tippet, ezért ezek kerülnek sorra gyakrabban. "alt": Altenar-odds is kell.
OP_GROUPS = [             # egy hívás = egy iroda x max. 5 bajnokság
    {"id": "roplabda", "kind": "volleyball", "w": 3, "alt": True, "t": {
        833: "Francia Ligue A (röplabda)", 501: "Német Bundesliga (röplabda)", 831: "Lengyel PlusLiga (röplabda)",
        44099: "Japán SV League (röplabda)", 517: "Olasz SuperLega (röplabda)"}},
    {"id": "roplabda_n", "kind": "volleyball", "w": 3, "alt": True, "t": {
        1468: "Brazil női Superliga (röplabda)", 44101: "Japán női SV League (röplabda)",
        567: "Olasz női A1 (röplabda)", 1173: "Lengyel női liga (röplabda)", 1175: "Francia női Ligue A (röplabda)"}},
    {"id": "roplabda_2", "kind": "volleyball", "w": 3, "alt": True, "t": {
        1444: "Olasz A2 (röplabda)", 1446: "Olasz női A2 (röplabda)", 24464: "Francia Ligue B (röplabda)",
        39659: "Lengyel 1. Liga (röplabda)", 586: "Bajnokok Ligája (röplabda)"}},
    {"id": "kezi", "kind": "handball", "w": 2, "alt": True, "t": {
        157: "Dán Herreligaen (kézilabda)", 149: "Német Bundesliga (kézilabda)", 921: "Német 2. HBL (kézilabda)",
        161: "Svéd Handbollsligan (kézilabda)", 19710: "Francia Proligue (kézilabda)"}},
    {"id": "kezi_2", "kind": "handball", "w": 2, "alt": True, "t": {
        816: "Magyar NB I (kézilabda)", 85: "Osztrák HLA (kézilabda)", 248: "Spanyol Asobal (kézilabda)",
        1404: "Portugál 1. Divisao (kézilabda)", 221: "Norvég Eliteserien (kézilabda)"}},
    {"id": "kosar", "kind": "basketball", "w": 2, "alt": True, "t": {
        648: "NCAA (egyetemi kosár)", 1562: "Brazil NBB (kosár)", 48014: "Német Pro B (kosár)",
        1502: "Japán B League (kosár)", 227: "Német BBL (kosár)"}},
    {"id": "kosar_2", "kind": "basketball", "w": 1, "alt": True, "t": {
        21384: "NCAA női (kosár)", 1189: "Francia LNB Elite 2 (kosár)", 48539: "Francia Nationale 1 (kosár)",
        1680: "Argentin LNB (kosár)", 263: "Lengyel PLK (kosár)"}},
    {"id": "hoki", "kind": "icehockey", "t": {
        844: "AHL (jégkorong)", 128: "Svájci National League (jégkorong)", 267: "Német DEL2 (jégkorong)",
        14361: "WHL (jégkorong)", 30398: "QMJHL (jégkorong)"}},
    {"id": "foci_a", "kind": "soccer", "t": {
        187: "Magyar NB I", 45: "Osztrák Bundesliga", 39: "Dán Superliga",
        172: "Cseh 1. liga", 170: "Horvát HNL"}},
    {"id": "foci_b", "kind": "soccer", "t": {
        131: "Holland Eerste Divisie", 9: "Belga Challenger Pro League", 135: "Osztrák 2. Liga",
        152: "Román Superliga", 171: "Ciprusi 1. osztály"}},
    {"id": "foci_c", "kind": "soccer", "t": {
        7: "Bajnokok Ligája", 173: "Angol National League", 136: "Ausztrál A-League",
        98: "Török 1. Lig", 200: "Északír Premiership"}},
]
OP_SPORT_ID = {"soccer": 10, "basketball": 11, "tennis": 12, "icehockey": 15, "handball": 22, "volleyball": 23}



def _op_lines(fmt, first, lo, hi, step):
    """Fél vonalak azonosítói: az OddsPapi vonalanként egyenletesen (step) növeli a sorszámot."""
    out = {}
    for i in range(int(hi - lo) + 1):
        mid = int(fmt.format(first + i * step))
        out[lo + i] = (mid, [mid, mid + 1])
    return out


# OddsPapi piac-azonosítók: piac -> (marketId, [kimenet-azonosítók]); 1X2: hazai, döntetlen, vendég.
# Hendikepnél a vonal a hazai csapaté. (A /markets lista alapján ellenőrizve, 2026-12-27.)
OP_MK = {
    "soccer": {"h2h": (101, [101, 102, 103]),
               "totals": {0.5: (106, [106, 107]), 1.5: (108, [108, 109]), 2.5: (1010, [1010, 1011]),
                          3.5: (1012, [1012, 1013]), 4.5: (1014, [1014, 1015])}},
    "basketball": {"h2h": (111, [111, 112]),    # minden piac hosszabbítással
                   "totals": _op_lines("11{}", 6, 100.5, 249.5, 2), "spreads": _op_lines("11{}", 358, -24.5, 24.5, 4)},
    "handball": {"h2h": (223, [223, 224, 225]),   # rendes játékidő
                 "totals": _op_lines("22{}", 8, 30.5, 89.5, 4), "spreads": _op_lines("22{}", 248, -14.5, 14.5, 4)},
    "icehockey": {"h2h": (151, [151, 152])},    # győztes, hosszabbítással és büntetőkkel
    "tennis": {"h2h": (121, [121, 122])},
    "volleyball": {"h2h": (231, [231, 232]),    # győztes (a meccs); hendikep: szettekben
                   "spreads": _op_lines("23{}", 19, -2.5, 2.5, 4)},
}
# HARMADIK FORRÁS: PinnFeed (ingyenes: napi 1000 hívás, 1 sport, 30 mp késés). Kulcs: PINNFEED_KEY titok.
PF_API = "https://pinnfeed.io"
PF_SPORTS = ("soccer", "tennis")   # a csomagban: foci (alap) + a választott tenisz; ami nincs benne, kimarad
PF_DAILY_MAX = 900        # napi hívás-plafon (a keret 1000)
PF_PAGE = 1000            # meccs/lekérés
PF_MAX_PAGES = 3          # sportonként legfeljebb ennyi oldal
PF_MAX_ROWS = 100         # értéklista: legfeljebb ennyi PinnFeed-sor
PF_MIN_LIMIT = 500        # csak ahol a Pinnacle legalább ennyi tétet enged (komolyabb, likvid bajnokságok)
# NEGYEDIK FORRÁS: PinnOdds (Pinnacle) + MoviOdds (bet365). Kulcsok: PINNODDS_KEY, MOVIODDS_KEY titok.
NV_PINN = "https://pinnodds.com/kit/v1/"
NV_MOVI = "https://moviodds.com/"
NV_PINN_DAILY = 90        # napi plafon (a keret 100)
NV_MOVI_MONTHLY = 4500    # havi plafon (a keret 5000)
NV_MAX_AGE = 900          # ennél régebben (mp) ellenőrzött bet365-árat nem használ
NV_MAX_DIFF = 0.10        # ha a két iroda esélye ennél jobban eltér, valószínűleg rossz a párosítás: kihagyja
NV_VALUE_ROWS = 80        # értéklista: sportonként legfeljebb ennyi (a leghamarabb kezdődő) sor
NV_RESULT_BYTES = 12_000_000   # az eredménylistából (legfrissebb elöl) legfeljebb ennyit olvas be
# sport: PinnOdds-szám, MoviOdds-név, magyar név, piacok, felkerüljön-e az értéklistára.
# Csak olyan piac, amely mindkét helyen ugyanazt jelenti: a röplabda-összpont a Pinnacle-nél szett, a bet365-nél pont;
# a kézilabda-győztes és a foci 1X2 kimenetei a MoviOddsnál nem egyértelműek (a foci -0.5 hendikep = győzelem).
NV_SPORTS = {
    "volleyball": {"pid": 14, "movi": "volleyball", "name": "Röplabda", "mks": ["h2h", "spreads"], "value": True},
    "handball": {"pid": 15, "movi": "handball", "name": "Kézilabda", "mks": ["totals", "spreads"], "value": True},
    "basketball": {"pid": 3, "movi": "basketball", "name": "Kosárlabda", "mks": ["h2h", "totals", "spreads"], "value": True},
    "icehockey": {"pid": 4, "movi": "ice_hockey", "name": "Jégkorong", "mks": ["h2h", "totals", "spreads"], "value": True},
    "americanfootball": {"pid": 5, "movi": "american_football", "name": "Amerikai foci",
                         "mks": ["h2h", "totals", "spreads"], "value": True},
    "rugby": {"pid": 7, "movi": "rugby_union", "name": "Rögbi", "mks": ["h2h", "totals", "spreads"], "value": True},
    "soccer": {"pid": 1, "movi": "soccer", "name": "Foci (sok bajnokság)", "mks": ["totals", "spreads"], "value": False},
}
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


def is_op(sport):
    """Az OddsPapi-ból jövő bajnokság (pl. soccer_op_187)."""
    return "_op_" in sport


def is_nv(sport):
    """A PinnOdds + MoviOdds párosból jövő sport (pl. volleyball_nv)."""
    return sport.endswith("_nv")


def is_ext(sport):
    """Nem a The Odds API-ból jön, ezért onnan nem kell sem oddsot, sem eredményt kérni."""
    return is_op(sport) or is_nv(sport)


def op_kind(sport):
    return sport.split("_op_", 1)[0]


def markets_for(sport):
    if is_nv(sport):
        return NV_SPORTS[sport[:-3]]["mks"]
    if is_soccer(sport):
        return MARKETS_SOCCER
    if sport.startswith("tennis_"):
        return MARKETS_TENNIS
    if is_op(sport):
        return MARKETS_OP.get(op_kind(sport), MARKETS_OTHER)
    return MARKETS_OTHER


def mk_name(sport, mk):
    if mk == "totals" and not (is_soccer(sport) or sport.startswith(("icehockey", "handball"))):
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
    unit = "gól" if (is_soccer(sport) or sport.startswith(("icehockey", "handball"))) else "pont"
    if mk == "totals":
        word = "Több" if side == "Over" else "Kevesebb"
        return f"{word} mint {point:g} {unit} (összesen)"
    if mk == "spreads":
        if not is_soccer(sport):
            return f"{side} {point:+g} {'szett-' if sport.startswith('volleyball') else ''}hendikeppel"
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


def rescale_bank(s):
    """Ha az induló tőke változott (1000 -> 50 000 Ft), minden pénzösszeget arányosan átvált."""
    old = s.get("start_bank") or START_BANK
    if old == START_BANK:
        return s
    k = START_BANK / old
    for b in s.get("open_bets", []) + s.get("settled", []):
        for f in ("stake", "profit"):
            if isinstance(b.get(f), (int, float)):
                b[f] = round(b[f] * k, 2)
    for x in s.get("history", []):
        x["equity"] = round(x["equity"] * k, 2)
    for f in ("cash", "equity"):
        if f in s:
            s[f] = round(s[f] * k, 2)
    s["start_bank"] = START_BANK
    print(f"Induló tőke átváltva: {old:g} -> {START_BANK:g} Ft")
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
            return rescale_bank(s)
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


def main_lines(sport, fp, info):
    """Az értéklistára: a sok vonalas (OddsPapi) teremsportoknál piaconként csak a fő (legkiegyenlítettebb) vonal."""
    if not is_nv(sport) and (not is_op(sport) or op_kind(sport) not in MARKETS_OP):
        return fp
    main = {}
    for k, p in fp.items():
        mk, _, point = info[k]
        if mk != "h2h" and (mk not in main or abs(p - 0.5) < main[mk][0]):
            main[mk] = (abs(p - 0.5), abs(point))
    return {k: p for k, p in fp.items() if info[k][0] == "h2h" or abs(info[k][2]) == main[info[k][0]][1]}


def same_match_elsewhere(state, sport, ev, kick):
    """Igaz, ha ugyanerre a meccsre egy MÁSIK forrásból már van tipp (így nincs dupla fogadás)."""
    kind, eid = sport.split("_", 1)[0], ev.get("id")
    pool = [l for legs in state.get("_mix", {}).values() for l in legs]
    for x in state["open_bets"] + state.get("shadow", {}).get("open", []) + pool:
        if x["event"] == eid or x["sport"].split("_", 1)[0] != kind or not x.get("home"):
            continue
        t = parse_iso(x["commence"])
        if t and abs((t - kick).total_seconds()) <= 1800 \
                and nv_pair_score(ev.get("home_team", ""), ev.get("away_team", ""), x["home"], x["away"])[0]:
            return True
    return False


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
        dup = same_match_elsewhere(state, sport, ev, kick)
        listed = not is_nv(sport) or (NV_SPORTS[sport[:-3]]["value"] and not dup)
        if listed and now < kick < now + timedelta(hours=VALUE_HOURS):
            for k, p in main_lines(sport, fp, info).items():
                need = (1 + MIN_EDGE) / p
                if not (MIN_ODDS <= need <= MAX_ODDS):
                    continue
                mk, side, point = info[k]
                mname = state["markets"].get(f"{sport}|{mk}", {}).get("name", sport)
                if ev.get("league"):
                    mname = f"{ev['league']} – {mk_name(sport, mk)}"
                row = {"sport": sport, "market": mname, "mk": mk,
                       "commence": kick.strftime("%Y-%m-%dT%H:%MZ"), "home": home, "away": away,
                       "pick": side, "point": point,
                       "tip": tip_label(sport, mk, side, point, home, away)}
                hk = f"{eid}|{k}"
                if hk not in hist and not is_nv(sport):   # az új forrás sok meccse túl nagyra növelné a data.json-t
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
        shadow_event(state, sport, ev, kick, now, fp, info, best, dup)
        wallet_event(state, sport, ev, kick, now, fp, info, dup)
        # meccsenként csak egy fogadás
        if bet or dup or not (now < kick < now + timedelta(hours=LOOKAHEAD_HOURS)):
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


def shadow_event(state, sport, ev, kick, now, fp, info, best, dup=False):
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
        if dup and not st.get("book"):   # az egy irodát figyelő szabály máshol nem kaphatta meg
            continue
        if st["id"] in mine or len(sh["open"]) >= SHADOW_MAX_OPEN:
            continue
        if st.get("kinds") and sport.split("_", 1)[0] not in st["kinds"]:
            continue
        offers = best
        if st.get("book"):   # csak ennek az egy irodának az oddsai
            only = [b for b in ev.get("bookmakers", []) if b.get("key") in ("pinnacle", st["book"])]
            offers = (event_offer(dict(ev, bookmakers=only), now) or ({}, {}, {}))[2]
        lo, hi = st.get("min_odds", MIN_ODDS), st.get("max_odds", MAX_ODDS)
        e_lo, e_hi = st.get("min_edge", MIN_EDGE), st.get("max_edge", MAX_EDGE)
        pick = None
        for k, p in fp.items():
            if k not in offers:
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
            price = offers[k][0]
            if not (lo <= price <= hi):
                continue
            edge = price * p - 1
            if e_lo <= edge <= e_hi and (pick is None or edge > pick[0]):
                pick = (edge, mk, side, point, price, p)
        if not pick:
            continue
        edge, mk, side, point, price, p = pick
        t = {"sid": st["id"], "event": eid, "sport": sport, "mk": mk,
             "pick": side, "point": point,
             "commence": kick.strftime("%Y-%m-%dT%H:%MZ"),
             "odds": round(price, 2), "min_odds": round((1 + e_lo) / p, 2),
             "p_open": round(p, 4), "p_close": None,
             "home": home, "away": ev.get("away_team", "")}
        if ev.get("league"):
            t["league"] = ev["league"]
        sh["open"].append(t)
        state.setdefault("_slips", []).append((st["id"], [make_leg(t)]))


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
        # OddsPapi: a záró oddsot a meccs után kapjuk meg (historical-odds), addig vár
        if is_ext(t["sport"]) and not t.get("close_final") and kick and now - kick < timedelta(days=3):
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


# ---------- 50 000 Ft-os tárcák: egyes tippek és mixek ----------
def wallet_defs():
    return SHADOW + MIXES


def make_leg(t):
    """Egy szelvény egyik meccse. min_odds: ezzel az oddsszal számol el."""
    leg = {k: t.get(k) for k in ("league",) if t.get(k)}
    leg |= {k: t.get(k) for k in ("event", "sport", "mk", "pick", "point", "commence", "home", "away",
                                 "odds", "min_odds", "p_open", "p_close")}
    leg["tip"] = tip_label(t["sport"], t["mk"], t["pick"], t.get("point"), t["home"], t["away"])
    leg["res"] = None
    return leg


def wallet_legs(state):
    """Minden nyitott szelvény minden, még eredmény nélküli lába."""
    return [l for w in state.get("wallets", {}).values() for s in w["open"] for l in s["legs"] if not l["res"]]


def wallet_equity(w):
    return w["cash"] + sum(s["stake"] for s in w["open"])


def wallet_place(w, legs, book="", retro=False):
    """Szelvény megkötése a szabályok szerint; False, ha valamelyik szabály nem engedi."""
    odds = price = 1.0
    for l in legs:
        odds *= l["min_odds"]
        price *= l["odds"]
    if price > MAX_ODDS + 1e-9 or price < MIN_ODDS:
        return False
    used = {l["event"] for s in w["open"] for l in s["legs"]}
    if any(l["event"] in used for l in legs):
        return False
    equity = wallet_equity(w)
    stake = float(math.floor(equity * MAX_STAKE_PCT / 10) * 10)   # 10 Ft-ra lefelé kerekítve
    exposure = sum(s["stake"] for s in w["open"])
    if stake <= 0 or exposure + stake > MAX_EXPOSURE * equity:
        return False
    w["cash"] = round(w["cash"] - stake, 2)
    w["open"].append({"legs": legs, "odds": round(odds, 2), "stake": stake, "book": book, "retro": retro})
    return True


def wallet_settle(w):
    """Lezárja azokat a szelvényeket, amelyeknek már biztos a sorsa: egy vesztes láb elég a
    vesztéshez, a visszajáró/érvénytelen láb 1.00-s oddsszal számít."""
    still = []
    for s in w["open"]:
        res = [l["res"] for l in s["legs"]]
        if "loss" in res:
            result, pay = "vesztett", 0.0
        elif all(res):
            odds = 1.0
            for l in s["legs"]:
                if l["res"] == "win":
                    odds *= l["min_odds"]
            result = "nyert" if "win" in res else "visszajár"
            pay = s["stake"] * odds
        else:
            still.append(s)
            continue
        w["cash"] = round(w["cash"] + pay, 2)
        s["result"], s["profit"] = result, round(pay - s["stake"], 2)
        w["n"] += 1
        w["wins"] += result == "nyert"
        w["retro"] += bool(s["retro"])
        if all(l.get("p_close") for l in s["legs"]):
            v = 1.0
            for l in s["legs"]:
                v *= l["min_odds"] * l["p_close"]
            w["clv_n"] += 1
            w["clv"] = round(w["clv"] + v - 1, 4)
        w["done"].append(s)
    w["open"] = still
    w["done"] = w["done"][-WALLET_KEEP:]


def wallets_init(state, now):
    """Tárcák létrehozása 50 000 Ft-tal. Első alkalommal a már lezárt tippeket is lejátssza."""
    first = "wallets" not in state
    ws = state.setdefault("wallets", {})
    for d in wallet_defs():
        ws.setdefault(d["id"], {"cash": START_BANK, "open": [], "done": [], "n": 0, "wins": 0,
                                "retro": 0, "clv_n": 0, "clv": 0.0})
    if not first:
        return
    need = {d["id"]: 1 + d.get("min_edge", MIN_EDGE) for d in SHADOW}
    for i, (com, sport, home, away, pick, odds, po, pc, res, score, sids) in enumerate(RETRO):
        for sid in sids:
            leg = make_leg({"event": f"retro{i}", "sport": sport, "mk": "h2h", "pick": pick, "commence": com,
                            "home": home, "away": away, "odds": odds, "min_odds": round(need[sid] / po, 2),
                            "p_open": po, "p_close": pc})
            leg.update(res=res, score=score)
            wallet_place(ws[sid], [leg], retro=True)
            wallet_settle(ws[sid])
    # a már futó, még el nem kezdődött árnyéktippek is bekerülnek
    for t in state.get("shadow", {}).get("open", []):
        kick = parse_iso(t["commence"])
        if kick and kick > now and t.get("home") and t["sid"] in ws:
            wallet_place(ws[t["sid"]], [make_leg(t)])


def wallet_event(state, sport, ev, kick, now, fp, info, dup=False):
    """Záró esély frissítése a szelvények lábain, és a mixekhez jó lábak gyűjtése irodánként."""
    eid = ev.get("id")
    if kick <= now:
        return
    for l in wallet_legs(state):
        k = okey(l["mk"], l["pick"], l["point"])
        if l["event"] == eid and k in fp:
            l["p_close"] = round(fp[k], 4)
    if dup or kick >= now + timedelta(hours=LOOKAHEAD_HOURS):
        return
    pool = state.setdefault("_mix", {})
    for bk in ev.get("bookmakers", []):
        last = parse_iso(bk.get("last_update", "")) or now
        if any(x in bk.get("key", "") for x in EXCLUDED_BOOKS) or (now - last).total_seconds() > STALE_MINUTES * 60:
            continue
        for mk in bk.get("markets", []):
            for o in mk.get("outcomes", []):
                pr = o.get("price")
                pt = to_float(o.get("point")) if mk.get("key") != "h2h" else None
                if not isinstance(pr, (int, float)) or pr <= 1 or not o.get("name") or not line_ok(mk.get("key"), pt):
                    continue
                k = okey(mk.get("key"), o["name"], pt)
                if k not in fp or not (0 <= pr * fp[k] - 1 <= MAX_EDGE):
                    continue
                mkey, side, point = info[k]
                pool.setdefault(bk.get("title", bk.get("key", "")), []).append({
                    "event": eid, "sport": sport, "mk": mkey, "pick": side, "point": point,
                    "commence": kick.strftime("%Y-%m-%dT%H:%MZ"), "home": ev.get("home_team", ""),
                    "away": ev.get("away_team", ""), "odds": round(pr, 2), "p_open": round(fp[k], 4),
                    "p_close": None, "league": ev.get("league"), "_p": fp[k], "_edge": pr * fp[k] - 1})


def build_mixes(pool, cfg):
    """Az összes szabályos mix, a legnagyobb közös előnnyel kezdve: [(előny, iroda, lábak)]."""
    out = []
    for book, legs in pool.items():
        by_event = {}   # meccsenként egy láb: a legnagyobb előnyű, ami a szabályba fér
        for l in legs:
            if not (cfg["min_leg"] <= l["odds"] <= cfg["max_leg"]) or l["_edge"] < cfg["leg_edge"] \
                    or l["_p"] < cfg.get("min_p", 0):
                continue
            if l["event"] not in by_event or l["_edge"] > by_event[l["event"]]["_edge"]:
                by_event[l["event"]] = l
        good = sorted(by_event.values(), key=lambda l: -l["_edge"])[:MIX_POOL]
        for combo in itertools.combinations(good, cfg["legs"]):
            price = p = 1.0
            for l in combo:
                price *= l["odds"]
                p *= l["_p"]
            if MIN_ODDS <= price <= MAX_ODDS and price * p - 1 >= cfg["min_edge"]:
                out.append((price * p - 1, book, combo))
    return sorted(out, key=lambda x: -x[0])


def wallet_mixes(state, pool):
    n = 0
    for cfg in MIXES:
        w, placed = state["wallets"][cfg["id"]], 0
        for _, book, combo in build_mixes(pool, cfg):
            if placed >= MIX_PER_RUN:
                break
            # a minimum odds lábanként: együtt pont az elvárt előnyt adják
            share = (1 + cfg["min_edge"]) ** (1 / len(combo))
            legs = [make_leg(dict(l, min_odds=round(share / l["_p"], 4))) for l in combo]
            placed += wallet_place(w, legs, book)
        n += placed
    return n


def wallet_result(l, hs, as_):
    l["res"] = outcome_result(l["mk"], l["pick"], l["point"], l["home"], l["away"], hs, as_)
    l["score"] = f"{int(hs)}-{int(as_)}"


def wallet_op_results(state, opi, now, done):
    """OddsPapi-lábak eredménye; egy tipp egy hívás, akkor is, ha több tárcában szerepel."""
    due = {}
    for l in wallet_legs(state):
        if is_op(l["sport"]) and parse_iso(l["commence"]) < now - timedelta(hours=4) \
                and (l["event"], l["pick"], l["point"]) not in done:
            due.setdefault((l["commence"], l["event"], l["mk"], l["pick"], l["point"]), []).append(l)
    for _, legs in sorted(due.items(), key=lambda x: x[0][:2])[:WALLET_OP_CALLS]:
        if opi.left() <= op_keep(now):
            break
        res, _ = op_result(opi, legs[0])
        for l in legs:
            l["res"], l["score"] = res, "-"


def wallets_run(state, now):
    """A futás végén: eredmények, lezárás, majd az új szelvények megkötése és az összesítés."""
    known = {(b["event"], b.get("mk", "h2h"), b["pick"], b.get("point")): b for b in state["settled"][-300:]}
    for l in wallet_legs(state):
        b = known.get((l["event"], l["mk"], l["pick"], l["point"]))
        if b:
            l["res"] = {"nyert": "win", "vesztett": "loss", "visszajár": "push"}.get(b["result"], "void")
            l["score"] = b.get("score")
        elif now - parse_iso(l["commence"]) > timedelta(days=5):
            l["res"], l["score"] = "void", "-"
    for w in state["wallets"].values():
        wallet_settle(w)
    for sid, legs in state.pop("_slips", []):
        wallet_place(state["wallets"][sid], legs)
    n = wallet_mixes(state, state.pop("_mix", {}))
    if n:
        state["notes"].append(f"50 000 Ft-os teszt: {n} új mix-szelvény.")
    rows = []
    for d in wallet_defs():
        w = state["wallets"][d["id"]]
        eq = round(wallet_equity(w), 2)
        rows.append({"id": d["id"], "name": d["name"], "mix": "legs" in d, "equity": eq,
                     "profit": round(eq - START_BANK, 2), "n": w["n"], "wins": w["wins"], "retro": w["retro"],
                     "open": len(w["open"]), "clv_n": w["clv_n"],
                     "clv": round(w["clv"] / w["clv_n"], 4) if w["clv_n"] else None})
    state["wallet_summary"] = rows


def ft(x, sign=False):
    return format(round(x), "+,d" if sign else ",d").replace(",", " ") + " Ft"


def wallet_lines(state):
    """Sorok a heti jelentéshez: melyik tárca pluszos vagy mínuszos."""
    rows = state.get("wallet_summary") or []
    if not rows:
        return []
    out = ["", f"<b>{ft(START_BANK)}-os teszt</b> (tárcánként)"]
    for r in rows:
        if not r["n"]:
            out.append(f"⚪ {h(r['name'])}: még nincs lezárt szelvény ({r['open']} nyitott)")
            continue
        icon = "🟢" if r["profit"] > 0 else "🔴" if r["profit"] < 0 else "⚪"
        out.append(f"{icon} {h(r['name'])}: <b>{ft(r['profit'], True)}</b> ({r['wins']}/{r['n']} nyert)")
    return out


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
        if stake < START_BANK * 0.0005:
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
        if ev.get("league"):
            bet["league"], bet["market"] = ev["league"], f"{ev['league']} – {mk_name(sport, mk)}"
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


def fd_result(results, b, kick):
    """A meccs végeredménye a football-data soraiból, vagy None."""
    rows = results.get(b["sport"], [])
    names = {r["home"] for r in rows} | {r["away"] for r in rows}
    h, a = map_team(b["home"], names), map_team(b["away"], names)
    if h and a:
        for r in rows:
            if r["home"] == h and r["away"] == a and abs((r["date"] - kick.replace(tzinfo=None)).days) <= 1:
                return r
    return None


def settle_soccer(state, results, now):
    for l in wallet_legs(state):
        kick = parse_iso(l["commence"])
        if l["sport"] in SOCCER and kick < now - timedelta(hours=3):
            r = fd_result(results, l, kick)
            if r:
                wallet_result(l, r["hg"], r["ag"])
    still = []
    for b in state["open_bets"]:
        kick = parse_iso(b["commence"])
        if b["sport"] not in SOCCER or not kick or kick > now - timedelta(hours=3):
            still.append(b)
            continue
        found = fd_result(results, b, kick)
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
    for l in wallet_legs(state):
        sc = done.get(l["event"]) if l["sport"] == sport else None
        if sc and None not in (sc.get(l["home"]), sc.get(l["away"])):
            wallet_result(l, sc[l["home"]], sc[l["away"]])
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


# ---------- OddsPapi (második forrás) ----------
class OpApi:
    """OddsPapi hívások: számolja a havi keretet, és betartja a hívások közti szünetet."""
    BASE = "https://api.oddspapi.io/v4"

    def __init__(self, key, op, limit):
        self.key, self.op, self.limit = key, op, limit
        self.spent = 0
        self.last = 0.0

    def left(self):
        return self.limit - self.spent

    def get(self, path, paid=True, **params):
        """(állapotkód, adat). paid=False: a keretet nem terheli (historical-odds)."""
        if paid:
            if self.left() < 1:
                return None, "nincs keret"
            self.spent += 1
            self.op["used"] = self.op.get("used", 0) + 1
        pause = 3.2 if not paid else 1.0
        wait = self.last + pause - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        params["apiKey"] = self.key
        url = f"{self.BASE}{path}?{urllib.parse.urlencode(params)}"
        try:
            with urllib.request.urlopen(url, timeout=90) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", errors="ignore")[:200]
            except Exception:
                body = ""
            return e.code, body
        except Exception as e:
            return None, str(e)[:200].replace(self.key, "***")
        finally:
            self.last = time.monotonic()


def op_budget(op, now):
    """Ennyi fizetős hívás jut erre a futásra: a hónapból maradt keret egyenletesen elosztva."""
    month = now.strftime("%Y-%m")
    if op.get("month") != month:
        op["month"] = month
        op["used"] = OP_START_USED.get(month, 0)
        op.pop("no_settle", None)
    days = calendar.monthrange(now.year, now.month)[1]
    runs_left = max(1, (days - now.day + 1) * RUNS_PER_DAY)
    rem = OP_MONTHLY - OP_RESERVE - op["used"] - OP_EXTRA_USED.get(month, 0)
    return max(0, math.ceil(rem / runs_left)) if rem > 0 else 0


def op_keep(now):
    """Ennyi hívásnak kell maradnia az új oddsokra, amikor eredményt kérne le (1 hívás/tipp)."""
    return 0 if now.hour < 12 else OP_ODDS_CALLS


def op_dig(d, key, wrap):
    """Az OddsPapi néha 'markets'/'outcomes'/'players' alá teszi az adatot, néha nem."""
    if not isinstance(d, dict):
        return None
    inner = d.get(wrap)
    if isinstance(inner, dict) and str(key) in inner:
        return inner[str(key)]
    return d.get(str(key))


def op_ids(kind, mk, point):
    """(marketId, [kimenet-azonosítók]) a bot piacához, vagy None."""
    cfg = OP_MK.get(kind, {})
    if mk == "h2h":
        return cfg.get("h2h")
    if mk in ("totals", "spreads") and point is not None:
        return cfg.get(mk, {}).get(float(point))
    return None


def op_home_point(mk, pick, point, away):
    """Hendikepnél az OddsPapi a hazai csapat vonalát tárolja: vendég -1.5 = hazai +1.5."""
    return -point if mk == "spreads" and pick == away and point is not None else point


def op_oid(kind, mk, pick, point, home, away):
    """A tipp kimenetének OddsPapi-azonosítója."""
    ids = op_ids(kind, mk, op_home_point(mk, pick, point, away))
    if not ids:
        return None, None
    mid, oids = ids
    if mk == "totals":
        return mid, oids[0] if pick == "Over" else oids[1]
    if pick == home:
        return mid, oids[0]
    if pick == away:
        return mid, oids[-1]
    if pick == "Draw" and len(oids) == 3:
        return mid, oids[1]
    return None, None


def op_names(kind, mk, home, away, point):
    if mk == "totals":
        return ["Over", "Under"]
    if mk == "spreads":
        return [home, away]
    return [home, "Draw", away] if len(OP_MK[kind]["h2h"][1]) == 3 else [home, away]


def op_book_markets(mks, kind, home, away):
    """Egy iroda OddsPapi-piacai a The Odds API formájában (h2h, totals)."""
    out, lines = [], {"totals": [], "spreads": []}
    for mk, entries in (("h2h", [(None, OP_MK[kind]["h2h"])]),
                        ("totals", list(OP_MK[kind].get("totals", {}).items())),
                        ("spreads", list(OP_MK[kind].get("spreads", {}).items()))):
        for point, (mid, oids) in entries:
            m = op_dig(mks, mid, "markets")
            if not isinstance(m, dict) or m.get("active") is False:
                continue
            prices = []
            for oid in oids:
                o = op_dig(m, oid, "outcomes") or {}
                pl = op_dig(o, 0, "players") or {}
                pr = pl.get("price")
                if pl.get("active") is False or not isinstance(pr, (int, float)) or pr <= 1:
                    break
                prices.append(pr)
            if len(prices) != len(oids):
                continue
            outs = [{"name": n, "price": pr} for n, pr in zip(op_names(kind, mk, home, away, point), prices)]
            if mk == "h2h":
                out.append({"key": "h2h", "outcomes": outs})
            else:
                lines[mk] += [dict(o, point=-point if mk == "spreads" and i else point) for i, o in enumerate(outs)]
    out += [{"key": mk, "outcomes": outs} for mk, outs in lines.items() if outs]
    return out


def op_event(fx, kind, pin, soft, names, now, alt=None):
    """Egy OddsPapi-meccs a The Odds API eseményformájában, hogy a bot többi része változatlan maradjon."""
    home = names.get(str(fx.get("participant1Id")))
    away = names.get(str(fx.get("participant2Id")))
    if not home or not away or home == away:
        return None
    ev = {"id": f"op_{fx.get('fixtureId')}", "commence_time": fx.get("startTime", ""),
          "home_team": home, "away_team": away, "bookmakers": []}
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for slug, title, src in (("pinnacle", "Pinnacle", pin), (OP_SOFT_BOOK, "bet365", soft),
                             (OP_ALT_BOOK, OP_ALT_NAME, alt)):
        b = ((src or {}).get("bookmakerOdds") or {}).get(slug)
        if not b or b.get("suspended") is True or b.get("bookmakerIsActive") is False:
            continue
        mks = op_book_markets(b.get("markets") or {}, kind, home, away)
        if mks:
            ev["bookmakers"].append({"key": slug, "title": title, "last_update": stamp, "markets": mks})
    return ev


def op_close_probs(hist, fid, kind, mk, point, start):
    """A kezdés előtti utolsó Pinnacle-árakból számolt valós esélyek a piac kimeneteire."""
    ids = op_ids(kind, mk, point)
    if not ids or not isinstance(hist, dict):
        return None
    fx = hist.get(fid) or hist.get(str(fid)) or hist
    pin = op_dig(fx, "pinnacle", "bookmakers")
    m = op_dig(pin, ids[0], "markets")
    prices = []
    for oid in ids[1]:
        o = op_dig(m, oid, "outcomes") or {}
        snaps = op_dig(o, 0, "players")
        if not isinstance(snaps, list):
            return None
        last = None
        for sn in snaps:
            t = parse_iso(str(sn.get("createdAt", "")))
            pr = sn.get("price")
            if not t or t > start or sn.get("active") is False or not isinstance(pr, (int, float)) or pr <= 1:
                continue
            if last is None or t >= last[0]:
                last = (t, pr)
        if not last:
            return None
        prices.append(last[1])
    return fair_probs(prices)


def op_pick_prob(hist, fid, kind, mk, pick, point, home, away, start):
    probs = op_close_probs(hist, fid, kind, mk, op_home_point(mk, pick, point, away), start)
    if not probs:
        return None
    names = op_names(kind, mk, home, away, point)
    return probs[names.index(pick)] if pick in names else None


def op_closing(state, opi, now):
    """Záró odds a meccs után, ingyen: tippek, árnyéktippek és a záró-lista sorai."""
    items = {}   # fixtureId -> [(típus, objektum)]
    recent = [b for b in state["open_bets"] + state["settled"][-300:] if is_op(b.get("sport", ""))]
    for b in recent:
        if not b.get("close_final"):
            items.setdefault(b["event"][3:], []).append(("bet", b))
    for t in state.get("shadow", {}).get("open", []):
        if is_op(t["sport"]) and not t.get("close_final"):
            items.setdefault(t["event"][3:], []).append(("shadow", t))
    for l in wallet_legs(state):
        if is_op(l["sport"]) and not l.get("close_final"):
            items.setdefault(l["event"][3:], []).append(("shadow", l))
    for k, row in state.get("close_hist", {}).items():
        if is_op(row.get("sport", "")) and not row.get("close_final"):
            items.setdefault(k.split("|", 1)[0][3:], []).append(("row", row))
    order = []
    for fid, lst in items.items():
        kick = parse_iso(lst[0][1]["commence"])
        if not kick or now - kick < timedelta(hours=3):
            continue   # még nem ért véget: az ingyenes lekérés csak lezárt meccsre működik
        if now - kick > timedelta(days=3):
            for _, x in lst:
                x["close_final"] = True   # feladja: marad az utolsó kezdés előtti mérés
            continue
        prio = 0 if any(kind == "bet" for kind, _ in lst) else (1 if any(kind == "shadow" for kind, _ in lst) else 2)
        order.append((prio, kick, fid, lst))
    done = 0
    for _, kick, fid, lst in sorted(order, key=lambda x: (x[0], x[1]))[:OP_CLOSE_PER_RUN]:
        st, hist = opi.get("/historical-odds", paid=False, fixtureId=fid, bookmakers="pinnacle")
        if st != 200:
            continue
        done += 1
        for typ, x in lst:
            sport = x["sport"]
            p = op_pick_prob(hist, fid, op_kind(sport), x.get("mk", "h2h"), x["pick"], x.get("point"),
                             x["home"], x["away"], kick)
            if p:
                if typ == "bet":
                    record_clv(state, x, p)
                elif typ == "shadow":
                    x["p_close"] = round(p, 4)
                else:
                    x["close_fair"] = round(1 / p, 2)
                    x["hours_before"] = 0
            x["close_final"] = True
    return done


def op_result(opi, b):
    """Egy tipp eredménye az OddsPapi-ból: ('win'/'loss'/'push'/'void' vagy None, állapotkód)."""
    mid, oid = op_oid(op_kind(b["sport"]), b.get("mk", "h2h"), b["pick"], b.get("point"), b["home"], b["away"])
    if not oid:
        return None, None
    st, data = opi.get("/settlements", fixtureId=b["event"][3:], outcomeId=oid)
    if st != 200:
        return None, st
    o = op_dig(op_dig(data, mid, "markets"), oid, "outcomes")
    res = str((op_dig(o, 0, "players") or {}).get("result", "")).upper()
    return {"WIN": "win", "HALFWIN": "win", "LOSE": "loss", "HALFLOSS": "loss",
            "PUSH": "push", "CANCELLED": "void"}.get(res), st


def op_settle(state, opi, now):
    """Eredmény az OddsPapi-tippekre (/settlements, 1 hívás/tipp). Előbb a Telegramon
    elküldött és a valódi (virtuális pénzes) tippek; a többit 5 nap után a bot érvényteleníti."""
    due = [b for b in state["open_bets"] if is_op(b["sport"]) and parse_iso(b["commence"])
           and parse_iso(b["commence"]) < now - timedelta(hours=4)]
    due.sort(key=lambda b: (not b.get("tip_sent"), b["paper"], b["commence"]))
    settled = set()
    for b in due:
        if opi.left() <= op_keep(now):   # az új oddsokra is maradjon; a CLV így is ingyen megvan
            break
        res, st = op_result(opi, b)
        if st in (401, 402, 403):
            state["op"]["no_settle"] = state["op"]["month"]
            state["notes"].append("OddsPapi: az eredmény-lekérés nem érhető el az ingyenes csomagban.")
            break
        if res:
            finish(state, b, res, "-")
            settled.add(id(b))
    state["open_bets"] = [b for b in state["open_bets"] if id(b) not in settled]
    return len(settled)


def run_oddspapi(state, now):
    key = os.environ.get("ODDSPAPI_KEY", "").strip()
    op = state.setdefault("op", {})
    for g in OP_GROUPS:   # a piacok mindig látszanak az oldalon, akkor is, ha most nincs kulcs
        for tid, name in g["t"].items():
            sport = f"{g['kind']}_op_{tid}"
            for mk in markets_for(sport):
                market(state, f"{sport}|{mk}", f"{name} – {mk_name(sport, mk)}")["available"] = bool(key)
    if not key:
        return
    limit = op_budget(op, now)
    opi = OpApi(key, op, limit)
    closed = op_closing(state, opi, now)
    settled = op_settle(state, opi, now) if op.get("no_settle") != op["month"] else 0
    if op.get("no_settle") != op["month"]:
        # amit a fő bot most zárt le, arra ne menjen újabb hívás
        done = {(b["event"], b["pick"], b.get("point")) for b in state["settled"][-300:]}
        wallet_op_results(state, opi, now, done)

    names = op.setdefault("names", {})
    last, empty = op.setdefault("last", {}), op.setdefault("empty", {})
    groups = [g for g in OP_GROUPS
              if not (parse_iso(empty.get(g["id"], "")) and parse_iso(empty[g["id"]]) > now)
              and not (parse_iso(last.get(g["id"], "")) and now - parse_iso(last[g["id"]]) < timedelta(hours=OP_REFETCH_HOURS))]
    # a fontosabb sportágak hamarabb kerülnek sorra: az utolsó lekérés óta eltelt idő x fontosság
    never = datetime(2000, 1, 1, tzinfo=timezone.utc)
    groups.sort(key=lambda g: -(now - (parse_iso(last.get(g["id"], "")) or never)).total_seconds() * g.get("w", 1))
    cands, fetched, seen = [], [], 0
    state["_value"] = []
    for g in groups[:2]:
        if opi.left() < 2:
            break
        tids = ",".join(str(t) for t in g["t"])
        st, pin = opi.get("/odds-by-tournaments", tournamentIds=tids, bookmaker="pinnacle")
        last[g["id"]] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        if st == 404:
            empty[g["id"]] = (now + timedelta(hours=OP_EMPTY_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
            continue
        if st != 200 or not isinstance(pin, list):
            state["notes"].append(f"OddsPapi-lekérés sikertelen ({g['id']}): {st} {str(pin)[:120]}")
            break
        horizon = now + timedelta(hours=LOOKAHEAD_HOURS)
        pin = [fx for fx in pin if parse_iso(fx.get("startTime", "")) and now < parse_iso(fx["startTime"]) < horizon]
        if not pin:
            continue
        st2, soft = opi.get("/odds-by-tournaments", tournamentIds=tids, bookmaker=OP_SOFT_BOOK)
        soft = {fx.get("fixtureId"): fx for fx in soft} if st2 == 200 and isinstance(soft, list) else {}
        # csapatnevek: csak ha új csapat jön (a bajnokságok csapatai ismétlődnek, így ritka)
        sid = OP_SPORT_ID[g["kind"]]
        need = {str(fx.get(k)) for fx in pin for k in ("participant1Id", "participant2Id")} - set(names)
        if need and opi.left() >= 1:
            st3, pa = opi.get("/participants", sportId=sid)
            if st3 == 200 and isinstance(pa, dict):
                for pid in need:
                    if pa.get(pid):
                        names[pid] = str(pa[pid])
        alt = {}
        if g.get("alt") and opi.left() >= 1:
            st4, al = opi.get("/odds-by-tournaments", tournamentIds=tids, bookmaker=OP_ALT_BOOK)
            alt = {fx.get("fixtureId"): fx for fx in al} if st4 == 200 and isinstance(al, list) else {}
        by_t = {}
        for fx in pin:
            fid = fx.get("fixtureId")
            ev = op_event(fx, g["kind"], fx, soft.get(fid), names, now, alt.get(fid))
            if ev:
                by_t.setdefault(fx.get("tournamentId"), []).append(ev)
        for tid, evs in by_t.items():
            sport = f"{g['kind']}_op_{tid}"
            mks = [mk for mk in markets_for(sport)
                   if state["markets"].get(f"{sport}|{mk}", {}).get("status") != "KIZÁRVA"]
            process_events(state, sport, evs, now, cands, mks)
            fetched.append(sport)
            seen += len(evs)
    state.pop("_seen", None)
    state.pop("_pin", None)
    update_statuses(state)
    place(state, cands)
    keep = [v for v in state.get("value_list", [])
            if v["sport"] not in fetched and parse_iso(v["commence"]) and parse_iso(v["commence"]) > now]
    vl = sorted(keep + state.pop("_value", []), key=lambda v: (v["commence"], v["market"]))
    state["value_list"] = vl[:VALUE_MAX_ROWS]
    # a nevek tárolója ne nőjön a végtelenségig
    if len(names) > 4000:
        op["names"] = dict(list(names.items())[-3000:])
    state["notes"].append(f"OddsPapi: {seen} meccs megnézve, {closed} záró odds lekérve, {settled} tipp lezárva; "
                          f"keret: {op['used'] + OP_EXTRA_USED.get(op['month'], 0)}/{OP_MONTHLY} hívás ebben a hónapban.")


# ---------- PinnFeed (harmadik forrás: Pinnacle-árak focira és teniszre) ----------
def pf_get(key, pf, path, **params):
    """(állapotkód, adat). Napi számlálóval, hogy sose lépjük túl az ingyenes keretet."""
    if pf.get("used", 0) >= PF_DAILY_MAX:
        return None, "napi keret elfogyott"
    pf["used"] = pf.get("used", 0) + 1
    time.sleep(1.1)   # ingyenes csomag: max. 1 hívás/mp
    url = f"{PF_API}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"x-api-key": key, "User-Agent": "fogado-bot"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", errors="ignore")[:200]
        except Exception:
            body = ""
        return e.code, body
    except Exception as e:
        return None, str(e)[:200].replace(key, "***")


def pf_tokens(name):
    return " ".join(sorted(norm(name.replace(",", " ")).split()))


def pf_same(a, b):
    a, b = pf_tokens(a), pf_tokens(b)
    if not a or not b:
        return False
    return a == b or a in b or b in a or difflib.SequenceMatcher(None, a, b).ratio() >= 0.75


def pf_kind(sport):
    for k in PF_SPORTS:
        if sport.startswith(k):
            return k
    return None


def pf_find(events, sport, home, away, kick):
    """A PinnFeed-meccs, ami ugyanaz, mint a bot (más forrásból jövő) meccse."""
    kind = pf_kind(sport)
    if not kind or not kick:
        return None
    for ev in events:
        if ev["kind"] != kind or abs((ev["start"] - kick).total_seconds()) > 3 * 3600:
            continue
        if pf_same(home, ev["home"]) and pf_same(away, ev["away"]):
            return ev
    return None


def pf_prob(ev, mk, pick, point, home, away):
    """A tipp kimenetének valós (árrés nélküli) esélye a PinnFeed Pinnacle-áraiból."""
    if mk == "h2h":
        role = "home" if pick == home else "away" if pick == away else "draw" if pick == "Draw" else None
        return ev["h2h"].get(role)
    if mk == "totals" and point is not None:
        return ev["tot"].get((pick.lower(), float(point)))
    return None


def pf_parse(raw, now):
    """Az API válaszából egyszerű meccslista: 1X2/győztes és gólszám valós esélyekkel."""
    out = []
    for e in raw:
        kind = str(e.get("sport", "")).lower()
        kind = "soccer" if kind.startswith("soccer") or kind == "football" else kind
        start = parse_iso(str(e.get("startTime", "")))
        if kind not in PF_SPORTS or not start or start <= now or e.get("live") or e.get("special"):
            continue
        if not e.get("home") or not e.get("away") or str(e.get("units") or "Regular") != "Regular":
            continue   # szöglet-, lap- stb. "álmeccsek" kimaradnak
        h2h, tot, lim = {}, {}, 0
        for m in e.get("markets") or []:
            if m.get("live") or m.get("alternate") or (m.get("period") not in (0, None)):
                continue
            lim = max(lim, to_float(m.get("maxStake")) or 0)
            outs = m.get("outcomes") or []
            if m.get("type") == "moneyline":
                probs = {}
                for o in outs:
                    p = o.get("fairProb")
                    if not isinstance(p, (int, float)) and isinstance(o.get("fair"), (int, float)) and o["fair"] > 1:
                        p = 1 / o["fair"]
                    if isinstance(p, (int, float)) and 0 < p < 1:
                        probs[str(o.get("name", "")).lower()] = p
                if "home" in probs and "away" in probs:
                    h2h = probs
            elif m.get("type") == "total":
                line = to_float(m.get("line"))
                for o in outs:
                    p = o.get("fairProb")
                    pt = to_float(o.get("points")) if o.get("points") is not None else line
                    nm = str(o.get("name", "")).lower()
                    if isinstance(p, (int, float)) and 0 < p < 1 and pt is not None and nm in ("over", "under"):
                        tot[(nm, abs(pt))] = p
        if h2h or tot:
            league = e.get("league") or {}
            out.append({"id": e.get("id"), "kind": kind, "start": start, "home": str(e["home"]),
                        "away": str(e["away"]), "league": str(league.get("name") or ""), "h2h": h2h, "tot": tot,
                        "limit": lim})
    return out


def pf_fetch(state, now):
    """Letölti a következő 2 nap foci- és teniszmeccseinek Pinnacle-árait (pár hívás futásonként)."""
    key = os.environ.get("PINNFEED_KEY", "").strip()
    if not key:
        return []
    pf = state.setdefault("pf", {})
    day = now.strftime("%Y-%m-%d")
    if pf.get("day") != day:
        pf["day"], pf["used"] = day, 0
    events = []
    for sport in PF_SPORTS:
        for page in range(PF_MAX_PAGES):
            st, data = pf_get(key, pf, "/v1/odds", sport=sport, live="prematch", main="true",
                              market="moneyline,total", limit=PF_PAGE, offset=page * PF_PAGE)
            if st == 403 and "not_in_plan" in str(data):
                break   # ez a sport nincs a csomagban
            if st != 200 or not isinstance(data, dict):
                state["notes"].append(f"PinnFeed-lekérés sikertelen ({sport}): {st} {str(data)[:120]}")
                break
            evs = data.get("events") or []
            events += pf_parse(evs, now)
            if len(evs) < PF_PAGE:
                break
    horizon = now + timedelta(hours=LOOKAHEAD_HOURS)
    return [e for e in events if e["start"] < horizon]


def pf_update_close(state, events, now):
    """Friss Pinnacle-esély a már futó (más forrásból jött) tippekre, árnyéktippekre és a
    záró-lista soraira, Odds API-kredit nélkül. Visszaadja a lefedett sportokat."""
    covered, missed, n = set(), set(), 0
    for b in state["open_bets"]:
        kick = parse_iso(b["commence"])
        if not kick or kick <= now or not pf_kind(b["sport"]):
            continue
        ev = pf_find(events, b["sport"], b["home"], b["away"], kick)
        p = pf_prob(ev, b.get("mk", "h2h"), b["pick"], b.get("point"), b["home"], b["away"]) if ev else None
        if p:
            record_clv(state, b, p)
            n += 1
            covered.add(b["sport"])
        else:
            missed.add(b["sport"])
    for row in state.get("close_hist", {}).values():
        kick = parse_iso(row["commence"])
        if not kick or kick <= now or not pf_kind(row["sport"]):
            continue
        ev = pf_find(events, row["sport"], row["home"], row["away"], kick)
        p = pf_prob(ev, row.get("mk", "h2h"), row["pick"], row.get("point"), row["home"], row["away"]) if ev else None
        if p:
            row["close_fair"] = round(1 / p, 2)
            row["hours_before"] = round((kick - now).total_seconds() / 3600, 1)
            covered.add(row["sport"])
        else:
            missed.add(row["sport"])
    for t in state.get("shadow", {}).get("open", []) + wallet_legs(state):
        kick = parse_iso(t["commence"])
        if not kick or kick <= now or not pf_kind(t["sport"]) or "home" not in t:
            continue
        ev = pf_find(events, t["sport"], t["home"], t["away"], kick)
        p = pf_prob(ev, t["mk"], t["pick"], t.get("point"), t["home"], t["away"]) if ev else None
        if p:
            t["p_close"] = round(p, 4)
    return covered - missed, n


def pf_value_rows(state, events, now):
    """Értéklista-sorok azokra a PinnFeed-meccsekre, amelyeket a bot más forrásból nem lát."""
    known = [v for v in state.get("value_list", []) if v.get("src") != "PinnFeed"] + list(state.get("close_hist", {}).values()) + state["open_bets"]
    rows = []
    for ev in sorted(events, key=lambda e: -e.get("limit", 0)):   # előbb a legnagyobb bajnokságok
        if ev["start"] > now + timedelta(hours=VALUE_HOURS) or ev.get("limit", 0) < PF_MIN_LIMIT:
            continue
        if any(pf_kind(x.get("sport", "")) == ev["kind"] and pf_find([ev], x["sport"], x["home"], x["away"],
                                                                     parse_iso(x["commence"])) for x in known):
            continue
        sport = f"{ev['kind']}_pf"
        league = ev["league"] or ("Foci" if ev["kind"] == "soccer" else "Tenisz")
        opts = [("h2h", ev["home"], None, ev["h2h"].get("home")), ("h2h", ev["away"], None, ev["h2h"].get("away"))]
        if ev["kind"] == "soccer":
            opts.insert(1, ("h2h", "Draw", None, ev["h2h"].get("draw")))
            opts += [("totals", nm.capitalize(), pt, p) for (nm, pt), p in ev["tot"].items() if line_ok("totals", pt)]
        for mk, side, point, p in opts:
            if not p:
                continue
            need = (1 + MIN_EDGE) / p
            if not (MIN_ODDS <= need <= MAX_ODDS):
                continue
            mname = f"{league} – {'Győztes' if ev['kind'] == 'tennis' else mk_name('soccer_', mk)}"
            rows.append({"sport": sport, "market": mname, "mk": mk, "src": "PinnFeed",
                         "commence": ev["start"].strftime("%Y-%m-%dT%H:%MZ"), "home": ev["home"],
                         "away": ev["away"], "pick": side, "point": point,
                         "tip": tip_label(sport, mk, side, point, ev["home"], ev["away"]),
                         "fair": round(1 / p, 2), "min_odds": round(need, 2)})
    return sorted(rows[:PF_MAX_ROWS], key=lambda r: r["commence"])


# ---------- PinnOdds + MoviOdds (negyedik forrás) ----------
NV_GENERIC = {"fc", "bc", "bk", "kk", "cb", "sc", "hc", "hk", "ks", "if", "ac", "as", "cd", "cf", "club", "volley",
              "volleyball", "basket", "basketball", "basquet", "handball", "handboll", "w", "women", "the", "de", "team"}
NV_MARK = re.compile(r"^(u\d\d|ii|iii|b|reserves?)$")
NV_WOMEN = re.compile(r"\(w\)|\bwomen|\bladies|\bfrauen|\bfemen|\bfemin|\bfemmin|\bkvinn|\bdamer?\b|\bwnba\b|\bgirls", re.I)


def nv_tokens(name):
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    toks = set(re.findall(r"[a-z0-9]+", s))
    return (toks - NV_GENERIC) or toks


def nv_name_score(a, b):
    """0 = más csapat, 1 = közös hosszú szó, 2 = az egyik név a másik része vagy nagyon hasonló, 3 = azonos."""
    a, b = nv_tokens(a), nv_tokens(b)
    if not a or not b or {x for x in a if NV_MARK.match(x)} != {x for x in b if NV_MARK.match(x)}:
        return 0
    if a == b:
        return 3
    if a <= b or b <= a or difflib.SequenceMatcher(None, " ".join(sorted(a)), " ".join(sorted(b))).ratio() >= 0.85:
        return 2
    return 1 if any(len(x) >= 5 for x in a & b) else 0


def nv_pair_score(h1, a1, h2, a2):
    """(pont, fordított-e): 0 pont = nem ugyanaz a meccs. A hazai/vendég sorrend a forrásoknál eltérhet."""
    best = (0, False)
    for swap, (h, a) in ((False, (h2, a2)), (True, (a2, h2))):
        x, y = nv_name_score(h1, h), nv_name_score(a1, a)
        if min(x, y) >= 1 and x + y >= 3 and x + y > best[0]:
            best = (x + y, swap)
    return best


def nv_match(ev, matches):
    """Az egyetlen legjobban illő bet365-meccs és hogy fordított-e; ha kettő egyformán jó, inkább egyik sem."""
    kick, women = parse_iso(ev["starts"]), bool(NV_WOMEN.search(f"{ev['league_name']} {ev['home']} {ev['away']}"))
    found = []
    for m in matches:
        t = parse_iso(m.get("kickoff_utc") or "")
        if not t or abs((t - kick).total_seconds()) > 1800:
            continue
        if bool(NV_WOMEN.search(f"{m.get('league')} {m['home']} {m['away']}")) != women:
            continue
        score, swap = nv_pair_score(ev["home"], ev["away"], m["home"], m["away"])
        if score:
            found.append((score, swap, m))
    found.sort(key=lambda x: -x[0])
    if not found or (len(found) > 1 and found[1][0] == found[0][0]):
        return None, False
    return found[0][2], found[0][1]


def nv_pinn_markets(ev, mks):
    """A PinnOdds teljes meccses (num_0) árai a The Odds API formájában."""
    n0 = (ev.get("periods") or {}).get("num_0") or {}
    home, away, out = ev["home"], ev["away"], []
    if n0.get("status") not in (None, "open"):
        return out
    ml = n0.get("money_line") or {}
    if "h2h" in mks and ml.get("home") and ml.get("away") and not ml.get("draw"):
        out.append({"key": "h2h", "outcomes": [{"name": home, "price": ml["home"]}, {"name": away, "price": ml["away"]}]})
    if "totals" in mks:
        outs = [{"name": n, "price": x.get(f), "point": x.get("points")}
                for x in (n0.get("totals") or {}).values() for n, f in (("Over", "over"), ("Under", "under"))]
        out.append({"key": "totals", "outcomes": outs})
    if "spreads" in mks:
        outs = []
        for x in (n0.get("spreads") or {}).values():
            if to_float(x.get("hdp")) is not None:
                outs += [{"name": home, "price": x.get("home"), "point": x["hdp"]},
                         {"name": away, "price": x.get("away"), "point": -x["hdp"]}]
        out.append({"key": "spreads", "outcomes": outs})
    return out


def nv_quote(q, kind):
    """(piac, vonal) egy bet365-árhoz, vagy None. Csak a biztosan azonos jelentésű piacok."""
    group, line = q.get("group_name"), str(q.get("line") or "")
    point = to_float(q.get("handicap") or line)
    if kind == "soccer":
        if group == "Goals Over/Under":
            return "totals", point
        return ("spreads", point) if group in ("Handicap 2-Way", "Asian Handicap") else None
    if kind == "volleyball":
        return {"Winner": ("h2h", None), "Line": ("spreads", point)}.get(group)
    if group != "Game":      # a "Game 3-Way" piac más szabály szerint számol el
        return None
    return {"To Win": ("h2h", None), "Total": ("totals", point), "Line": ("spreads", point)}.get(line)


def nv_movi_markets(m, ev, swap, kind, mks):
    """A bet365 árai, a PinnOdds csapatneveivel."""
    names = {m["home"]: ev["away"] if swap else ev["home"], m["away"]: ev["home"] if swap else ev["away"],
             "Over": "Over", "Under": "Under"}
    out = {}
    for q in m.get("quotes") or []:
        got, name = nv_quote(q, kind), names.get(q.get("side"))
        if not got or not name or q.get("suspended") or got[0] not in mks or (got[0] != "h2h" and got[1] is None):
            continue
        if (got[0] == "totals") != (name in ("Over", "Under")):
            continue
        out.setdefault(got[0], []).append({"name": name, "price": to_float(q.get("odds_dec")), "point": got[1]})
    return [{"key": k, "outcomes": v} for k, v in out.items()]


def nv_events(pinn, movi, kind, now):
    """A két lista közös alakban: (minden Pinnacle-meccs a következő 48 órából, ebből mennyihez van bet365-ár)."""
    mks, stamp, out, paired = NV_SPORTS[kind]["mks"], now.strftime("%Y-%m-%dT%H:%M:%SZ"), [], 0
    soft = [m for m in movi if not m.get("in_play") and m.get("home") and m.get("away")
            and (to_float(m.get("polled_age_s")) or 0) <= NV_MAX_AGE]
    for e in pinn:
        kick = parse_iso(e.get("starts") or "")
        if not kick or not (now < kick < now + timedelta(hours=LOOKAHEAD_HOURS)) or e.get("parent_id") \
                or not e.get("home") or not e.get("away") \
                or re.search(r"corner|booking|card|specials", e.get("league_name") or "", re.I):
            continue
        ev = {"id": f"nv_{e['event_id']}", "commence_time": e["starts"], "home_team": e["home"], "away_team": e["away"],
              "league": f"{NV_SPORTS[kind]['name'].split(' (')[0]}: {e.get('league_name') or ''}",
              "bookmakers": [{"key": "pinnacle", "title": "Pinnacle", "last_update": stamp,
                              "markets": nv_pinn_markets(e, mks)}]}
        m, swap = nv_match(e, soft)
        if m:
            bk = {"key": "bet365", "title": "bet365", "last_update": stamp,
                  "markets": nv_movi_markets(m, e, swap, kind, mks)}
            a = event_offer(ev, now)
            b = event_offer(dict(ev, bookmakers=[dict(bk, key="pinnacle")]), now)   # a bet365 árrés nélküli esélyei
            common = set(a[0]) & set(b[0]) if a and b else ()
            if common and max(abs(a[0][k] - b[0][k]) for k in common) <= NV_MAX_DIFF:
                ev["bookmakers"].append(bk)
                paired += 1
        out.append(ev)
    return out, paired


class NvApi:
    """PinnOdds- és MoviOdds-hívások a saját keretükkel. A hibaszöveg sosem kerül ki (nyilvános a napló)."""

    def __init__(self, state, now):
        self.keys = {"pinn": os.environ.get("PINNODDS_KEY", "").strip(), "movi": os.environ.get("MOVIODDS_KEY", "").strip()}
        self.nv = state.setdefault("nv", {})
        for field, name, period in (("day", "pinn", now.strftime("%Y-%m-%d")), ("month", "movi", now.strftime("%Y-%m"))):
            if self.nv.get(field) != period:
                self.nv[field], self.nv[name] = period, 0

    def get(self, who, path, max_bytes=None, **params):
        """(állapot, adat); max_bytes: csak a válasz eleje kell, ilyenkor a nyers szöveget adja."""
        if self.nv[who] >= (NV_PINN_DAILY if who == "pinn" else NV_MOVI_MONTHLY):
            return "keret", None
        self.nv[who] += 1
        time.sleep(3.1)   # mindkettőnél percenként legfeljebb 20-30 hívás
        url = (NV_PINN if who == "pinn" else NV_MOVI) + path + "?" + urllib.parse.urlencode(params)
        head = {"x-portal-apikey" if who == "pinn" else "X-API-Key": self.keys[who], "User-Agent": "fogado-bot",
                "Accept-Encoding": "gzip"}
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=head), timeout=90) as r:
                unzip = zlib.decompressobj(31) if r.headers.get("Content-Encoding") == "gzip" else None
                buf = bytearray()
                while not max_bytes or len(buf) < max_bytes:
                    part = r.read(65536)
                    if not part:
                        break
                    buf += unzip.decompress(part) if unzip else part
            text = buf.decode("utf-8", errors="ignore")
            return 200, text if max_bytes else json.loads(text)
        except urllib.error.HTTPError as e:
            return e.code, None
        except Exception as e:
            return type(e).__name__, None


def nv_parse_results(text):
    """A MoviOdds eredménylistájának eleje: meccsenként egy objektum, a levágott utolsó kimarad."""
    i = text.find("[", text.find('"results"'))
    dec, out = json.JSONDecoder(), []
    while i > 0:
        i += 1
        while i < len(text) and text[i] in " \r\n\t,":
            i += 1
        if i >= len(text) or text[i] != "{":
            break
        try:
            x, end = dec.raw_decode(text, i)
        except ValueError:
            break
        out.append(x)
        i = end - 1
    return out


def nv_score_of(r, kind):
    """(hazai, vendég) a fogadás szerint: röplabdánál nyert szettek, focinál és kézilabdánál a rendes játékidő."""
    def pair(s):
        m = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", str(s or ""))
        return (int(m[1]), int(m[2])) if m else None
    if kind == "volleyball":
        sets = [pair(x) for x in str(r.get("final_score") or "").split(",")]
        if None in sets:
            return None
        hs, as_ = sum(a > b for a, b in sets), sum(b > a for a, b in sets)
        return (hs, as_) if max(hs, as_) == 3 and min(hs, as_) < 3 else None   # félbehagyott meccs nem számít
    per = [pair(p.get("score")) for p in r.get("periods") or []]
    if kind in ("soccer", "handball") and len(per) > 2:
        return None   # hosszabbítás volt: a rendes játékidő állása itt nem biztos
    return pair(r.get("final_score"))


def nv_outcome(x, hs, as_, kind):
    """A tipp eredménye, vagy None, ha a végeredményből nem dönthető el."""
    mk = x.get("mk", "h2h")
    if hs == as_ and mk == "h2h":
        return None if kind == "icehockey" else "push"   # hokinál a szétlövés nincs a végeredményben
    if hs == as_ and mk == "totals" and kind == "icehockey":
        hs += 1   # a szétlövés győztese +1 gólt kap
    return outcome_result(mk, x["pick"], x.get("point"), x["home"], x["away"], hs, as_)


def nv_result(x, results, kind):
    """(eredmény, "hazai-vendég") a listából, vagy (None, None)."""
    kick, hits = parse_iso(x["commence"]), []
    women = bool(NV_WOMEN.search(f"{x.get('league')} {x['home']} {x['away']}"))
    for r in results:
        end = parse_iso(r.get("finished_at") or "")
        if r.get("status") != "finished" or not end or not (timedelta(minutes=45) < end - kick < timedelta(hours=8)):
            continue
        if bool(NV_WOMEN.search(f"{r.get('league')} {r.get('home')} {r.get('away')}")) != women:
            continue
        score, swap = nv_pair_score(x["home"], x["away"], r.get("home") or "", r.get("away") or "")
        if score:
            hits.append((score, swap, r))
    hits.sort(key=lambda t: -t[0])
    if not hits or (len(hits) > 1 and hits[1][0] == hits[0][0]):
        return None, None
    sc = nv_score_of(hits[0][2], kind)
    if not sc:
        return None, None
    hs, as_ = sc[::-1] if hits[0][1] else sc
    return nv_outcome(x, hs, as_, kind), f"{hs}-{as_}"


def nv_close_prob(ev, x):
    """A tipp záró valós esélye a PinnOdds záró áraiból (ugyanazon a vonalon), vagy None."""
    n0 = (ev.get("periods") or {}).get("num_0") or {}
    mk, point = x.get("mk", "h2h"), x.get("point")
    if mk == "h2h":
        row, sides = n0.get("money_line") or {}, ("home", "away")
        pos = 0 if x["pick"] == x["home"] else 1
    elif mk == "totals":
        row = next((v for v in (n0.get("totals") or {}).values() if to_float(v.get("points")) == float(point)), {})
        sides, pos = ("over", "under"), 0 if x["pick"] == "Over" else 1
    else:
        hdp = point if x["pick"] == x["home"] else -point
        row = next((v for v in (n0.get("spreads") or {}).values() if to_float(v.get("hdp")) == float(hdp)), {})
        sides, pos = ("home", "away"), 0 if x["pick"] == x["home"] else 1
    pr = [to_float((row.get(s) or {}).get("close")) for s in sides]
    return fair_probs(pr)[pos] if all(p and p > 1 for p in pr) else None


def nv_items(state, kind):
    """A sport nyitott tippjei, árnyéktippjei és szelvény-lábai."""
    sport = f"{kind}_nv"
    bets = [b for b in state["open_bets"] if b["sport"] == sport]
    return bets, [t for t in state.get("shadow", {}).get("open", []) + wallet_legs(state) if t["sport"] == sport]


def nv_closing(state, api, kind, now):
    """Záró Pinnacle-odds a már elkezdődött meccsekre."""
    bets, rest = nv_items(state, kind)
    due = [x for x in bets + rest if not x.get("close_final") and parse_iso(x["commence"]) < now - timedelta(minutes=15)]
    if not due:
        return 0
    kicks = [parse_iso(x["commence"]) for x in due]
    start = max(min(kicks), now - timedelta(days=3)) - timedelta(minutes=30)
    params = {"sport_id": NV_SPORTS[kind]["pid"], "from": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
              "to": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 500}
    found = {}
    for _ in range(3):
        st, d = api.get("pinn", "closing", **params)
        if st != 200 or not isinstance(d, dict):
            break
        found.update({f"nv_{e['event_id']}": e for e in d.get("events") or []})
        if not d.get("next"):
            break
        params["cursor"] = d["next"]
    n = 0
    for x in due:
        ev = found.get(x["event"])
        if ev:
            p = nv_close_prob(ev, x)
            if p and any(x is b for b in bets):
                record_clv(state, x, p)
            elif p:
                x["p_close"] = round(p, 4)
            n += bool(p)
            x["close_final"] = True
        elif now - parse_iso(x["commence"]) > timedelta(days=2):
            x["close_final"] = True   # feladja: marad az utolsó kezdés előtti mérés
    return n


def nv_settle(state, api, kind, now):
    """Végeredmények: egy hívás az egész sportágra."""
    bets, rest = nv_items(state, kind)
    legs = [x for x in rest if "res" in x]   # az árnyéktippnek csak a CLV-je számít
    old = [x for x in bets + legs if parse_iso(x["commence"]) < now - timedelta(hours=3)]
    if not old:
        return 0
    st, text = api.get("movi", "results", max_bytes=NV_RESULT_BYTES, sport=NV_SPORTS[kind]["movi"])
    if st != 200:
        return 0
    results, done = nv_parse_results(text), set()
    for x in old:
        res, score = nv_result(x, results, kind)
        if not res:
            continue
        if any(x is b for b in bets):
            finish(state, x, res, score)
            done.add(id(x))
        else:
            x["res"], x["score"] = res, score
    state["open_bets"] = [b for b in state["open_bets"] if id(b) not in done]
    return len(done)


def run_pinnmovi(state, now):
    api = NvApi(state, now)
    ready = all(api.keys.values())
    for kind, cfg in NV_SPORTS.items():
        for mk in cfg["mks"]:
            market(state, f"{kind}_nv|{mk}", f"{cfg['name']} – {mk_name(kind + '_nv', mk)}")["available"] = ready
    if not ready:
        return
    state["_value"], cands, fetched, bad = [], [], [], []
    seen = paired = closed = settled = 0
    for kind, cfg in NV_SPORTS.items():
        sport = f"{kind}_nv"
        closed += nv_closing(state, api, kind, now)
        settled += nv_settle(state, api, kind, now)
        st, pinn = api.get("pinn", "markets", sport_id=cfg["pid"], event_type="prematch")
        st2, movi = api.get("movi", "odds", sport=cfg["movi"]) if st == 200 else (None, None)
        if st != 200 or st2 != 200:
            bad.append(f"{cfg['name']}: {st if st != 200 else st2}")
            continue
        events, n = nv_events(pinn.get("events") or [], movi.get("matches") or [], kind, now)
        mks = [mk for mk in cfg["mks"] if state["markets"][f"{sport}|{mk}"]["status"] != "KIZÁRVA"]
        process_events(state, sport, events, now, cands, mks)
        mine = sorted((v for v in state["_value"] if v["sport"] == sport), key=lambda v: v["commence"])[:NV_VALUE_ROWS]
        state["_value"] = [v for v in state["_value"] if v["sport"] != sport] + mine
        fetched.append(sport)
        seen, paired = seen + len(events), paired + n
    state.pop("_seen", None)
    state.pop("_pin", None)
    update_statuses(state)
    place(state, cands)
    keep = [v for v in state.get("value_list", [])
            if v["sport"] not in fetched and parse_iso(v["commence"]) and parse_iso(v["commence"]) > now]
    state["value_list"] = sorted(keep + state.pop("_value", []), key=lambda v: (v["commence"], v["market"]))[:VALUE_MAX_ROWS]
    if bad:
        state["notes"].append("PinnOdds/MoviOdds-lekérés sikertelen: " + "; ".join(bad))
    state["notes"].append(f"PinnOdds + MoviOdds: {seen} meccs, ebből {paired} mindkét irodánál; {closed} záró odds, "
                          f"{settled} tipp lezárva; keret: ma {api.nv['pinn']}/{NV_PINN_DAILY}, "
                          f"a hónapban {api.nv['movi']}/{NV_MOVI_MONTHLY}.")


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
                        + ("A teszt alatt heti egy jelentést küldök, hétfőn reggel 9-kor." if WEEKLY_ONLY else
                           "Ide küldöm a tippeket (naponta 3 ellenőrzés, csak ha van értékes meccs), "
                           "és esténként egy összefoglalót."))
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
    if WEEKLY_ONLY:
        # csendes mód: a tipp ugyanúgy bekerül a mérésbe (tip_sent), csak üzenet nem megy róla
        for b in sorted(new, key=lambda b: -b["edge"])[:TIPS_PER_RUN]:
            b["tip_sent"] = True
        state["tips"] = tip_stats(state)
        return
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


# ---------- heti jelentés ----------
def pct(x):
    return f"{x * 100:+.1f}%" if x is not None else "még nincs"


def weekly_text(state, today):
    """today: a jelentés napja (magyar dátum). Az előző 7 nap meccseit összegzi, plusz az összesítést."""
    first, last = today - timedelta(days=7), today - timedelta(days=1)
    lo, hi = first.isoformat(), last.isoformat()
    week = {"open_bets": [b for b in state["open_bets"] if lo <= b["date"] <= hi],
            "settled": [b for b in state["settled"] if lo <= b["date"] <= hi]}
    w, t = tip_stats(week), tip_stats(state)
    lines = ["📊 <b>Heti jelentés</b> · " + first.strftime("%m.%d.") + "–" + last.strftime("%m.%d."), "",
             "<b>Elmúlt 7 nap</b>",
             f"Tippek: {w['sent']} · lezárt: {w['settled']} (nyert: {w['wins']})",
             f"ROI: {pct(w['roi'])} · CLV: {pct(w['clv'])} ({w['measured']} mért)"]
    done = [b for b in week["settled"] if b.get("tip_sent")]
    for b in done[-10:]:
        icon = {"nyert": "✅", "vesztett": "❌"}.get(b["result"], "↩️")
        lines.append(f"{icon} {h(b['home'])} – {h(b['away'])}: {h(b.get('score') or '-')} · "
                     f"{h(b.get('tip') or b['pick'])} ({b['tip_odds']:.2f})")
    if len(done) > 10:
        lines.append(f"… és még {len(done) - 10} (a weboldalon)")
    status = "IGEN ✅" if t["go_live"] else f"MÉG NEM (kell: {GO_LIVE_MIN_TIPS} mért tipp és +1% CLV)"
    lines += ["", "<b>Összesen</b>",
              f"Tippek: {t['sent']} · lezárt: {t['settled']} (nyert: {t['wins']})",
              f"ROI (a minimum oddsra számolva): {pct(t['roi'])}",
              f"Átlagos CLV: {pct(t['clv'])} ({t['measured']} mért)",
              f"Fő bankroll (csak bizonyított piacok): {ft(state.get('equity', START_BANK))} (indulás: {ft(START_BANK)})"]
    if t["by_market"]:
        lines.append("Piaconként: " + h(" · ".join(f"{k}: {pct(v['clv'])} ({v['n']})"
                                                    for k, v in t["by_market"].items())))
    lines.append(f"Átállás valódi pénzre: {status}")
    if shadow_line(state):
        lines.append(h(shadow_line(state)))
    lines += wallet_lines(state)
    lines += ["", f"Utolsó frissítés: {h(state.get('updated', '-'))}"]
    if page_url():
        lines.append(page_url())
    return "\n".join(lines)


def weekly(send):
    """Hetente egyszer küld, hétfőn WEEKLY_HOUR után. send=False: csak kiírja (próba)."""
    from zoneinfo import ZoneInfo
    local = utcnow().astimezone(ZoneInfo("Europe/Budapest"))
    state = load_state()
    state["notes"] = []
    text = weekly_text(state, local.date())
    if not send:
        print(text)
        return
    if local.weekday() != 0 or local.hour < WEEKLY_HOUR:
        print("Most nincs jelentésidő (hétfő 9:00 után, magyar idő szerint).")
        return
    week = local.strftime("%G-W%V")
    if os.path.exists(WEEKLY_PATH):
        with open(WEEKLY_PATH, encoding="utf-8") as f:
            if json.load(f).get("week") == week:
                print("Az e heti jelentés már kiment.")
                return
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chat = tg_chat(state, token) if token else None
    if not chat or not tg_send(state, token, chat, text):
        raise SystemExit("A heti jelentés nem ment ki: " + ("; ".join(state["notes"]) or "nincs TELEGRAM_TOKEN"))
    with open(WEEKLY_PATH, "w", encoding="utf-8") as f:
        json.dump({"week": week, "sent": local.strftime("%Y-%m-%d %H:%M")}, f)
    print("Heti jelentés elküldve.")


# ---------- futás ----------
def main():
    now = utcnow()
    state = load_state()
    state["notes"] = []

    # 1) foci: múltbeli ellenőrzés piaconként + eredmények
    wallets_init(state, now)
    hist, results = load_soccer()
    for key, (code, name) in SOCCER.items():
        for mk in markets_for(key):
            m = market(state, f"{key}|{mk}", f"{name} – {mk_name(key, mk)}")
            if hist.get(key, {}).get(mk):
                m["hist"] = hist_eval(hist[key][mk])
    settle_soccer(state, results, now)

    # PinnFeed: friss Pinnacle-esély a futó tippekre (kredit nélkül)
    pf_events, pf_covered = [], set()
    try:
        pf_events = pf_fetch(state, now)
        pf_covered, pf_n = pf_update_close(state, pf_events, now)
        if pf_events:
            state["notes"].append(f"PinnFeed: {len(pf_events)} meccs, {pf_n} tipp záró esélye frissítve; "
                                  f"ma {state['pf']['used']}/{PF_DAILY_MAX} hívás.")
    except Exception as e:
        state["notes"].append(f"PinnFeed hiba: {str(e)[:200]}")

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
                      if not is_ext(b["sport"]) and parse_iso(b["commence"]) and parse_iso(b["commence"]) < now - timedelta(hours=4)
                      and (b["sport"] not in SOCCER or b.get("tip_sent")
                           or parse_iso(b["commence"]) < now - timedelta(days=2))})
        for sport in due:
            if spent + 2 > budget:
                break
            settle_with_scores(state, api, sport, now)
            spent += 2
        # az 50 000 Ft-os tárcák eredményei: korlátozott plusz kredit, előbb ahol a legtöbb láb vár
        # (a scores végpont 3 napra néz vissza, régebbit nem érdemes kérni)
        wait = {}
        for l in wallet_legs(state):
            if not is_ext(l["sport"]) and l["sport"] not in due \
                    and timedelta(hours=4) < now - parse_iso(l["commence"]) < timedelta(days=3):
                wait[l["sport"]] = wait.get(l["sport"], 0) + 1
        for sport in sorted(wait, key=lambda k: (-wait[k], k))[:WALLET_CREDITS // 2]:
            if spent + 2 > budget:
                break
            settle_with_scores(state, api, sport, now)
            spent += 2

        # 4) melyik sportokat kérjük le: előbb ahol hamarosan kezdődő fogadásunk van,
        #    aztán ahol van aktív piac, végül a próbák (körbe-körbe)
        # ami PinnFeed-ből már friss záró esélyt kapott, azt nem kell kreditért újra lekérni
        soon = [b["sport"] for b in state["open_bets"]
                if b["sport"] not in pf_covered and parse_iso(b["commence"]) and now < parse_iso(b["commence"]) < now + timedelta(hours=SOON_HOURS)]
        soon += [x["sport"] for x in state.get("close_hist", {}).values()
                 if x["sport"] not in pf_covered and parse_iso(x["commence"]) and now < parse_iso(x["commence"]) < now + timedelta(hours=SOON_HOURS)]
        sports = sorted({k.split("|")[0] for k in state["markets"] if not is_ext(k.split("|")[0])})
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
            if k not in order and not is_ext(k) and sport_mks(k):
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

    try:
        run_oddspapi(state, now)
    except Exception as e:  # a második forrás hibája sose állítsa meg a botot
        state["notes"].append(f"OddsPapi hiba: {str(e)[:200]}")
    try:
        run_pinnmovi(state, now)
    except Exception as e:
        state["notes"].append(f"PinnOdds/MoviOdds hiba: {type(e).__name__}")
    try:
        old_pf = [v for v in state.get("value_list", []) if v.get("src") == "PinnFeed"]
        rest = [v for v in state.get("value_list", []) if v.get("src") != "PinnFeed"]
        new_pf = pf_value_rows(state, pf_events, now) if pf_events else \
            [v for v in old_pf if parse_iso(v["commence"]) and parse_iso(v["commence"]) > now]
        state["value_list"] = sorted(rest + new_pf, key=lambda v: (v["commence"], v["market"]))[:VALUE_MAX_ROWS]
    except Exception as e:
        state["notes"].append(f"PinnFeed-értéklista hiba: {str(e)[:200]}")
    void_old(state, now)
    update_statuses(state)
    shadow_close(state, now)
    wallets_run(state, now)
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
    if "--heti" in sys.argv:
        weekly(send=True)
    elif "--heti-proba" in sys.argv:
        weekly(send=False)
    else:
        main()
