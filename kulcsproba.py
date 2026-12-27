"""
Kulcspróba: megvan-e és működik-e a PINNODDS_KEY és a MOVIODDS_KEY titok.
A napló nyilvános, ezért csak állapotkódot, darabszámot és mezőneveket ír ki, a válasz szövegét és a kulcsot soha.
"""
import gzip
import json
import os
import time
import urllib.error
import urllib.request

PINN = "https://pinnodds.com/kit/v1/"
MOVI = "https://moviodds.com/"
TESTS = {
    "PINNODDS_KEY": ("x-portal-apikey", [
        ("röplabda", PINN + "markets?sport_id=14&event_type=prematch"),
        ("kézilabda", PINN + "markets?sport_id=15&event_type=prematch"),
        ("kosár", PINN + "markets?sport_id=3&event_type=prematch"),
        ("röplabda záró", PINN + "closing?sport_id=14&limit=100")]),
    "MOVIODDS_KEY": ("X-API-Key", [
        ("röplabda", MOVI + "odds?sport=volleyball"),
        ("kézilabda", MOVI + "odds?sport=handball"),
        ("kosár", MOVI + "odds?sport=basketball"),
        ("röplabda eredmény", MOVI + "results?sport=volleyball")]),
}


def shape(x, depth=0):
    """Csak a szerkezet: mezőnevek és típusok, értékek nélkül."""
    if depth > 6:
        return "..."
    if isinstance(x, dict):
        return {k: shape(v, depth + 1) for k, v in list(x.items())[:25]}
    if isinstance(x, list):
        return [len(x), shape(x[0], depth + 1)] if x else [0]
    return type(x).__name__


def call(url, header, key):
    req = urllib.request.Request(url, headers={header: key, "Accept-Encoding": "gzip", "User-Agent": "fogado-bot"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return r.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:  # a hibaüzenet szövege nem kerül a naplóba
        return type(e).__name__, None


def main():
    for name, (header, tests) in TESTS.items():
        key = os.environ.get(name, "").strip()
        print(f"== {name}: {'megvan' if key else 'HIÁNYZIK'}")
        if not key:
            continue
        for label, url in tests:
            code, d = call(url, header, key)
            print(f"  {label}: {code}")
            if d is not None:
                print("   ", json.dumps(shape(d), ensure_ascii=False)[:2500])
            time.sleep(3)


if __name__ == "__main__":
    main()
