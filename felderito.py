"""
OddsPapi felderítő, 2. kör: egyszer kell lefuttatni (Actions -> "OddsPapi felderites").
Megnézi, hogy az ingyenes csomag adja-e a Pinnacle-oddsokat, mely sportokban és
bajnokságokban van most sok meccs, milyen piacok jönnek, és milyen formában.
Az eredményt a felderites.txt fájlba írja. A kulcsot sehova nem írja ki.
Kb. 15 lekérést használ a havi 250-es keretből.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone

KEY = os.environ.get("ODDSPAPI_KEY", "").strip()
BASE = "https://api.oddspapi.io/v4"
OUT = []
CALLS = [0]
SPORTS = {10: "Foci", 11: "Kosárlabda", 12: "Tenisz", 15: "Jégkorong", 25: "Asztalitenisz"}
SOFT_BOOKS = ("unibet", "bet365", "betano", "williamhill", "1xbet", "betway")


def clean(s):
    s = str(s)
    return s.replace(KEY, "***") if KEY else s


def log(*a):
    line = " ".join(clean(x) for x in a)
    print(line)
    OUT.append(line)


def section(title):
    log("")
    log("=" * 8, title, "=" * 8)


def get(path, **params):
    time.sleep(2)  # az OddsPapi min. 0,5 s szünetet kér a hívások között
    CALLS[0] += 1
    params["apiKey"] = KEY
    url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            body = r.read().decode("utf-8", errors="ignore")
            return r.status, json.loads(body)
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", errors="ignore")[:400]
        except Exception:
            body = ""
        return e.code, clean(body)
    except Exception as e:
        return None, clean(e)


def busy_tournaments(sport_id, top=10):
    st, tours = get("/tournaments", sportId=sport_id)
    if not isinstance(tours, list):
        log("állapot:", st, tours)
        return []
    busy = [t for t in tours if (t.get("upcomingFixtures") or 0) > 0]
    busy.sort(key=lambda t: -(t.get("upcomingFixtures") or 0))
    log(f"állapot: {st} | bajnokság: {len(tours)} | ahol van közelgő meccs: {len(busy)} | "
        f"közelgő meccs összesen: {sum(t.get('upcomingFixtures') or 0 for t in busy)}")
    log("első kulcsok:", list(tours[0].keys())[:20] if tours else "-")
    for t in busy[:top]:
        log(" ", t.get("tournamentId"), "|", t.get("categoryName"), "-", t.get("tournamentName"),
            "| közelgő:", t.get("upcomingFixtures"), "| jövőbeli:", t.get("futureFixtures"))
    return busy


def show_odds(title, tids, book):
    section(f"{title}: {book} oddsok ({len(tids)} bajnokság)")
    if not tids:
        log("nincs bajnokság")
        return None
    st, odds = get("/odds-by-tournaments", tournamentIds=",".join(map(str, tids)), bookmaker=book)
    log("állapot:", st)
    if not isinstance(odds, list):
        log(str(odds)[:400])
        return None
    log("meccsek száma:", len(odds))
    if not odds:
        return odds
    log("meccs kulcsai:", list(odds[0].keys()))
    mk_count = Counter()
    for fx in odds:
        for b in (fx.get("bookmakerOdds") or {}).values():
            mk_count.update((b.get("markets") or {}).keys())
    log("leggyakoribb piac-azonosítók (azonosító: hány meccsnél):", mk_count.most_common(25))
    for fx in odds[:4]:
        names = {k: v for k, v in fx.items() if "articipant" in k or "Name" in k or "name" in k}
        log("-", fx.get("startTime"), "| státusz:", fx.get("statusId"), "|", json.dumps(names, ensure_ascii=False)[:200])
        for slug, b in list((fx.get("bookmakerOdds") or {}).items())[:1]:
            mks = b.get("markets") or {}
            for mid in list(mks.keys())[:3]:
                outs = (mks[mid] or {}).get("outcomes") or {}
                row = []
                for oid, o in list(outs.items())[:4]:
                    p = (o.get("players") or {}).get("0") or {}
                    row.append(f"{oid}={p.get('price')}({'aktív' if p.get('active', True) else 'zárt'}"
                               f",{str(p.get('changedAt', ''))[:16]})")
                log("   ", slug, "piac", mid, ":", " ".join(row))
    return odds


def main():
    log("OddsPapi felderítés, 2. kör", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    if not KEY:
        log("HIBA: nincs ODDSPAPI_KEY titok beállítva a GitHubon.")
        return

    section("1. Elérhető irodák a csomagban")
    st, acc = get("/account")
    log("állapot:", st)
    books = []
    if isinstance(acc, dict):
        for sub in acc.get("subscriptions") or []:
            if sub.get("is_active"):
                books = sorted((sub.get("bookmakers") or {}).keys())
        log("irodák száma:", len(books))
        log("pinnacle benne van:", any(b.startswith("pinnacle") for b in books),
            "|", [b for b in books if b.startswith("pinnacle")])
        log("ismert nagy irodák:", [b for b in books if b.split(".")[0] in SOFT_BOOKS])
        log("teljes lista:", ", ".join(books))
    else:
        log(acc)

    section("2. Piacok leírása")
    st, mk = get("/markets")
    log("állapot:", st)
    if isinstance(mk, list):
        log("piacok száma:", len(mk), "| kulcsok:", list(mk[0].keys())[:15] if mk else "-")
        shown = 0
        for m in mk:
            txt = json.dumps(m, ensure_ascii=False)
            if shown < 40 and any(w in txt.lower() for w in ("1x2", "moneyline", "winner", "total", "both")):
                log(" ", txt[:220])
                shown += 1
    else:
        log(str(mk)[:400])

    busy = {}
    for sid, name in SPORTS.items():
        section(f"3. {name} (sportId {sid}): bajnokságok, ahol most van meccs")
        busy[sid] = busy_tournaments(sid)

    soft = next((b for b in books if b.split(".")[0] in SOFT_BOOKS), "unibet")
    for sid, name in SPORTS.items():
        tids = [t.get("tournamentId") for t in busy.get(sid, [])[:5]]
        show_odds(f"4. {name}", tids, "pinnacle")
        if sid == 10:
            show_odds(f"4. {name}", tids, soft)

    section("Kész")
    log("felhasznált hívás:", CALLS[0])


if __name__ == "__main__":
    try:
        main()
    finally:
        with open("felderites.txt", "w", encoding="utf-8") as f:
            f.write("\n".join(OUT) + "\n")
