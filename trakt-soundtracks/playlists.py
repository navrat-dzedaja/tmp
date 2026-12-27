#!/usr/bin/env python3
"""soundtracky.csv -> soukromé playlisty na Spotify. Jen standardní knihovna.

Bere řádky s pouzit=ano. Opakované spuštění přidá jen to, co ještě chybí.
"""
import argparse, base64, csv, hashlib, json, os, re, secrets, time, unicodedata, webbrowser
import urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

API = os.environ.get("SPOTIFY_API", "https://api.spotify.com/v1")
ACCOUNTS = os.environ.get("SPOTIFY_ACCOUNTS", "https://accounts.spotify.com")
REDIRECT = "http://127.0.0.1:8888/callback"
SCOPE = "playlist-modify-private"
NAMES = {"film": "Soundtracky – filmy", "serial": "Soundtracky – seriály"}
PLAYLIST_MAX = 9900


def save_json(path, data, private=False):
    tmp = Path(f"{path}.tmp")
    if private:
        tmp.unlink(missing_ok=True)
        os.close(os.open(tmp, os.O_CREAT | os.O_WRONLY, 0o600))
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


def load_json(path, default):
    return json.loads(Path(path).read_text(encoding="utf-8")) if Path(path).exists() else default


class Spotify:
    def __init__(self, client_id, token_file, manual):
        self.client_id, self.file, self.manual = client_id, token_file, manual
        self.token = load_json(token_file, None)
        if not self.token or self.token.get("client_id") != client_id:
            self.login()

    def token_request(self, **form):
        body = urllib.parse.urlencode({"client_id": self.client_id, **form}).encode()
        with urllib.request.urlopen(f"{ACCOUNTS}/api/token", body, timeout=30) as r:
            t = json.load(r)
        self.token = {"client_id": self.client_id, "access": t["access_token"],
                      "refresh": t.get("refresh_token") or self.token["refresh"],
                      "expires": time.time() + t["expires_in"] - 60}
        save_json(self.file, self.token, private=True)

    def login(self):
        verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(16)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        url = f"{ACCOUNTS}/authorize?" + urllib.parse.urlencode({
            "client_id": self.client_id, "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPE,
            "state": state, "code_challenge_method": "S256", "code_challenge": challenge})
        print(f"Přihlas se ke Spotify:\n{url}\n")
        if self.manual:
            query = urllib.parse.urlsplit(input("Vlož celou adresu, na kterou tě to přesměrovalo: ").strip()).query
        else:
            got = {}

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    u = urllib.parse.urlsplit(self.path)
                    if u.path == "/callback":
                        got["query"] = u.query
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.end_headers()
                    self.wfile.write("Hotovo, okno můžeš zavřít.".encode())

                def log_message(self, *a):
                    pass
            with HTTPServer(("127.0.0.1", 8888), Handler) as srv:
                webbrowser.open(url)
                while "query" not in got:
                    srv.handle_request()
            query = got["query"]
        q = dict(urllib.parse.parse_qsl(query))
        if q.get("state") != state or "code" not in q:
            raise SystemExit(f"Přihlášení selhalo: {q.get('error', 'neplatná odpověď')}")
        self.token_request(grant_type="authorization_code", code=q["code"], redirect_uri=REDIRECT,
                           code_verifier=verifier)

    def call(self, method, path, body=None, **params):
        url = f"{API}/{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
        for attempt in range(6):
            if time.time() > self.token["expires"]:
                self.token_request(grant_type="refresh_token", refresh_token=self.token["refresh"])
            req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None, method=method,
                                         headers={"Authorization": "Bearer " + self.token["access"],
                                                  "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                text = e.read().decode(errors="replace")
                if e.code == 404:
                    return None
                wait = int(e.headers.get("Retry-After") or 2 ** attempt)
                if e.code == 429 and ("QUOTA_EXCEEDED" in text or wait > 300):
                    raise SystemExit("Spotify kvóta je vyčerpaná. Spusť skript později znovu, naváže.")
                # Zápis po chybě serveru neopakujeme, mohl projít a vznikly by duplicity.
                if e.code == 429 or (e.code >= 500 and method == "GET"):
                    time.sleep(wait + 1)
                    continue
                raise SystemExit(f"Spotify {method} {path}: {e.code} {text[:300]}")
            except OSError as e:
                if method != "GET":
                    raise SystemExit(f"Spotify {method} {path}: {e}")
                time.sleep(2 ** attempt)
        raise SystemExit(f"Spotify neodpovídá: {method} {path}")


def norm(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"original|motion picture|soundtrack|score|music from|deluxe|edition|the\b", " ", s)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


ALBUM_FILLER = set("""a an and the of from for by to in on original motion picture film movie soundtrack ost score music
album series tv television netflix amazon prime hbo limited deluxe expanded edition extended version complete remastered
anniversary mgm vol volume official""".split())


def album_words(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower().replace("'", "")
    return set(re.findall(r"[a-z0-9]+", s)) - ALBUM_FILLER


def is_score(name):
    return bool(re.search(r"\bscore\b", name, re.I))


def candidates(sp, row, market):
    """ID alb od nejspolehlivějšího: přímý odkaz, čárový kód, hledání podle názvu a interpreta."""
    if row["spotify_id"]:
        yield row["spotify_id"]

    def search(q, limit):
        return sp.call("GET", "search", q=q[:250], type="album", limit=limit, market=market)["albums"]["items"]

    upc = re.sub(r"\D", "", row["upc"])
    for code in dict.fromkeys([upc, upc.lstrip("0"), upc.zfill(13)] if upc else []):
        # Kód může být v databázi chybně, název se musí aspoň překrývat.
        yield from (a["id"] for a in search(f"upc:{code}", 1)
                    if album_words(a["name"]) & (album_words(row["album"]) | album_words(row["nazev"])))
    various = norm(row["interpret"]) == "various artists"
    first = re.split(r",|&| feat| and ", row["interpret"])[0].strip()
    for q in (f'{row["album"]} {"" if various else first}', f'album:"{row["nazev"]}"' + ("" if various else f' artist:"{first}"')):
        for a in search(q, 10):
            if not is_score(a["name"]) == is_score(row["album"]) and various:
                continue
            artists = {norm(x["name"]) for x in a["artists"]}
            same_artist = various or any(x and x in norm(row["interpret"]) for x in artists)
            if album_words(a["name"]) == album_words(row["album"]) and same_artist and a["total_tracks"] > 3:
                yield a["id"]


def album_tracks(sp, album_id, market):
    """(přehratelné skladby, počet všech)"""
    out, total, offset = [], 0, 0
    while True:
        page = sp.call("GET", f"albums/{album_id}/tracks", limit=50, offset=offset, market=market)
        if page is None:
            return [], 0
        items = [t for t in page["items"] if t]
        total += len(items)
        out += [[t["uri"], f'{norm(t["name"])}|{norm(t["artists"][0]["name"])}', t["name"],
                 ", ".join(x["name"] for x in t["artists"])] for t in items
                if t.get("is_playable", True)]
        offset += 50
        if not page.get("next"):
            return out, total


def find_tracks(sp, row, market):
    """Skladby prvního vydání, které jde v dané zemi aspoň z poloviny přehrát; jinak nejúplnějšího."""
    best, seen = [], set()
    for aid in candidates(sp, row, market):
        if aid in seen:
            continue
        seen.add(aid)
        tracks, total = album_tracks(sp, aid, market)
        if len(tracks) > len(best):
            best = tracks
        if tracks and len(tracks) * 2 >= total:
            return tracks
    return best


def export(path, songs, missing):
    """CSV: skladby podle filmu/seriálu. Odkaz na YouTube je vyhledávání, ne konkrétní video."""
    def youtube(text):
        return "https://music.youtube.com/search?" + urllib.parse.urlencode({"q": text})

    out, seen = [], set()
    for row, (uri, key, name, artists) in songs:
        title = (row["typ"], row["nazev"], row["rok"])
        if (title, key) not in seen:
            seen.add((title, key))
            out.append([*title, name, artists, row["album"], "https://open.spotify.com/track/" + uri.split(":")[-1],
                        youtube(f"{artists} {name}")])
    for row in missing:
        out.append([row["typ"], row["nazev"], row["rok"], "(není na Spotify)", row["interpret"], row["album"], "",
                    youtube(f'{row["album"]} {row["interpret"]}')])
    out.sort(key=lambda x: (x[0], x[1].lower(), x[2]))  # stabilní: pořadí na albu zůstává
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["typ", "nazev", "rok", "skladba", "interpret", "album", "spotify", "youtube_hledani"])
        w.writerows(out)
    print(f"Zapsáno {len(out)} řádků pro {len({tuple(x[:3]) for x in out})} titulů do {path}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("csv", nargs="?", default="soundtracky.csv")
    ap.add_argument("--client-id", default=os.environ.get("SPOTIFY_CLIENT_ID"))
    ap.add_argument("--na-album", type=int, default=0, metavar="N", help="nejvýš N skladeb z alba (výchozí: všechny)")
    ap.add_argument("--zeme", default="CZ", help="země účtu, podle ní se vynechají nepřehratelné skladby (výchozí CZ)")
    ap.add_argument("--manual", action="store_true", help="adresu po přihlášení vložit ručně")
    ap.add_argument("--export", metavar="CSV", help="jen zapsat seznam skladeb s odkazy, nic nevytvářet")
    ap.add_argument("--dry-run", action="store_true", help="jen vyhledat, nic nevytvářet")
    args = ap.parse_args()
    if not args.client_id:
        ap.error("chybí --client-id (viz README)")
    with open(args.csv, encoding="utf-8-sig", newline="") as f:
        text = f.read()
    delim = ";" if text.split("\n", 1)[0].count(";") > 3 else ","  # Excel v češtině ukládá středníky
    rows = [r for r in csv.DictReader(text.splitlines(), delimiter=delim)
            if r["pouzit"].strip().lower() == "ano" and r["album"]]
    sp = Spotify(args.client_id, "spotify-token.json", args.manual)
    cache = load_json("spotify-cache.json", {})
    state = load_json("spotify-playlists.json", {})
    wanted, missing, songs = {}, [], []
    for n, row in enumerate(rows, 1):
        key = "|".join([row["spotify_id"], row["upc"], row["album"], row["interpret"]])
        if key not in cache:
            cache[key] = find_tracks(sp, row, args.zeme)
            save_json("spotify-cache.json", cache)
        tracks = cache[key]
        if not tracks:
            missing.append(row)
            continue
        songs += [(row, t) for t in tracks[:args.na_album or None]]
        wanted.setdefault(row["typ"], []).extend(tracks[:args.na_album or None])
        if n % 25 == 0:
            print(f"  alba {n}/{len(rows)}", flush=True)
    print(f"Na Spotify nalezeno {len(rows) - len(missing)}/{len(rows)} alb.")
    for r in missing:
        print(f'  chybí: {r["nazev"]} – {r["album"]} {r["odkaz"]}')
    if args.export:
        export(args.export, songs, missing)
        return
    for typ, tracks in wanted.items():
        lists = state.setdefault(typ, [])
        done_uri = {t[0] for p in lists for t in p["tracks"]}
        done_name = {t[1] for p in lists for t in p["tracks"]}
        new = []
        for uri, name, *_ in tracks:
            if uri not in done_uri and name not in done_name:
                done_uri.add(uri)
                done_name.add(name)
                new.append([uri, name])
        print(f"{NAMES[typ]}: {len(new)} nových skladeb")
        if args.dry_run:
            continue
        while new:
            if not lists or len(lists[-1]["tracks"]) >= PLAYLIST_MAX:
                name = NAMES[typ] + (f" {len(lists) + 1}" if lists else "")
                p = sp.call("POST", "me/playlists", {"name": name, "public": False,
                                                     "description": "Z historie na Traktu"})
                lists.append({"id": p["id"], "tracks": []})
                save_json("spotify-playlists.json", state)
                print(f'  vytvořen „{name}“: {p["external_urls"]["spotify"]}')
            cur = lists[-1]
            batch = new[:min(100, PLAYLIST_MAX - len(cur["tracks"]))]
            if sp.call("POST", f'playlists/{cur["id"]}/items', {"uris": [t[0] for t in batch]}) is None:
                raise SystemExit("Playlist už neexistuje. Smaž spotify-playlists.json a spusť znovu.")
            cur["tracks"] += batch
            save_json("spotify-playlists.json", state)
            new = new[len(batch):]


if __name__ == "__main__":
    main()
