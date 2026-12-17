"""
OddsPapi felderítő: egyszer kell lefuttatni. Megnézi, mit enged az ingyenes
csomag (sportok, bajnokságok, TippmixPro, Pinnacle), és milyen az adatok
formája. Az eredményt a felderites.txt fájlba írja. A kulcsot sehova nem írja ki.
Kb. 6-8 lekérést használ a havi keretből.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

KEY = os.environ.get("ODDSPAPI_KEY", "").strip()
BASE = "https://api.oddspapi.io/v4"
OUT = []


def clean(s):
    s = str(s)
    return s.replace(KEY, "***") if KEY else s


def log(*a):
    line = " ".join(clean(x) for x in a)
    print(line)
    OUT.append(line)


def get(path, **params):
    params["apiKey"] = KEY
    url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=40) as r:
            body = r.read().decode("utf-8", errors="ignore")
            heads = {k: v for k, v in r.headers.items() if "limit" in k.lower() or "remaining" in k.lower()}
            return r.status, json.loads(body), heads
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", errors="ignore")[:400]
        except Exception:
            body = ""
        return e.code, clean(body), {}
    except Exception as e:
        return None, clean(e), {}


def shape(x, depth=0, maxd=6):
    """Rövid leírás az adat szerkezetéről (kulcsok, első elemek)."""
    pad = "  " * depth
    if depth > maxd:
        return pad + "…"
    if isinstance(x, dict):
        keys = list(x.keys())
        lines = [pad + f"{{{len(keys)} kulcs: {', '.join(map(str, keys[:12]))}{' …' if len(keys) > 12 else ''}}}"]
        for k in keys[:2]:
            v = x[k]
            if isinstance(v, (dict, list)):
                lines.append(pad + f"  [{k}] ->")
                lines.append(shape(v, depth + 2, maxd))
            else:
                lines.append(pad + f"  {k} = {str(v)[:60]}")
        return "\n".join(lines)
    if isinstance(x, list):
        lines = [pad + f"[lista, {len(x)} elem]"]
        if x:
            lines.append(shape(x[0], depth + 1, maxd))
        return "\n".join(lines)
    return pad + str(x)[:80]


def section(title):
    log("")
    log("=" * 8, title, "=" * 8)


def main():
    log("OddsPapi felderítés", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    if not KEY:
        log("HIBA: nincs ODDSPAPI_KEY titok beállítva a GitHubon.")
        return

    section("1. Fiók / csomag")
    st, data, heads = get("/account")
    log("állapot:", st, "| fejlécek:", heads)
    log(json.dumps(data, ensure_ascii=False)[:1500] if not isinstance(data, str) else data)

    section("2. Sportok")
    st, sports, _ = get("/sports")
    log("állapot:", st)
    if isinstance(sports, list):
        for s in sports:
            name = str(s.get("sportName", s.get("slug", ""))).lower()
            if any(w in name for w in ("soccer", "football", "basket", "hockey", "tennis")):
                log(" ", s.get("sportId"), "-", s.get("sportName", s.get("slug")))
    else:
        log(sports)

    section("3. Foci bajnokságok (az első 60, ahol van közelgő meccs)")
    st, tours, _ = get("/tournaments", sportId=10)
    log("állapot:", st)
    tid_pl = None
    if isinstance(tours, list):
        busy = [t for t in tours if (t.get("upcomingFixtures") or 0) + (t.get("futureFixtures") or 0) > 0]
        for t in busy[:60]:
            log(" ", t.get("tournamentId"), "|", t.get("categoryName"), "-", t.get("tournamentName"),
                "| közelgő:", t.get("upcomingFixtures"), t.get("futureFixtures"))
            if t.get("tournamentSlug") == "premier-league" and t.get("categorySlug") == "england":
                tid_pl = t.get("tournamentId")
        log("összes foci bajnokság:", len(tours), "| közelgő meccses:", len(busy))
    else:
        log(tours)
    tid_pl = tid_pl or 17

    for book in ("tippmixpro", "pinnacle"):
        section(f"4. Oddsok: Premier League, {book}")
        st, odds, heads = get("/odds-by-tournaments", tournamentIds=tid_pl, bookmaker=book)
        log("állapot:", st, "| fejlécek:", heads)
        if isinstance(odds, list):
            log("meccsek száma:", len(odds))
            if odds:
                log(shape(odds[0]))
                bo = odds[0].get("bookmakerOdds", {})
                for slug, b in list(bo.items())[:1]:
                    mk = b.get("markets", {})
                    log("piac-azonosítók (első 15):", list(mk.keys())[:15])
                    m101 = mk.get("101")
                    if m101:
                        for oid, o in m101.get("outcomes", {}).items():
                            p = o.get("players", {}).get("0", {})
                            log("  101-es piac, kimenet", oid, "ár:", p.get("price"),
                                "| betslip:", str(p.get("betslip"))[:120])
                    log("fixturePath:", str(b.get("fixturePath"))[:150])
        elif isinstance(odds, dict):
            log(shape(odds))
        else:
            log(odds)

    section("5. Meccsek névvel (fixtures)")
    now = datetime.now(timezone.utc)
    st, fx, _ = get("/fixtures", sportId=10, tournamentId=tid_pl,
                    **{"from": now.strftime("%Y-%m-%d"), "to": (now + timedelta(days=4)).strftime("%Y-%m-%d")})
    log("állapot:", st)
    log(shape(fx) if not isinstance(fx, str) else fx)

    section("6. Csapatnevek (participants)")
    st, pa, _ = get("/participants", sportId=10)
    log("állapot:", st)
    if isinstance(pa, (list, dict)):
        log(shape(pa, maxd=3))
    else:
        log(pa)

    section("Kész")


if __name__ == "__main__":
    try:
        main()
    finally:
        with open("felderites.txt", "w", encoding="utf-8") as f:
            f.write("\n".join(OUT) + "\n")
