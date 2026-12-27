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


def find_album(sp, row):
    if row["spotify_id"]:
        return row["spotify_id"]
    upc = re.sub(r"\D", "", row["upc"])
    for code in dict.fromkeys([upc, upc.lstrip("0"), upc.zfill(13)] if upc else []):
        items = sp.call("GET", "search", q=f"upc:{code}", type="album", limit=1)["albums"]["items"]
        if items:
            return items[0]["id"]
    q = f'{row["album"]} {row["interpret"]}'[:240]
    for a in sp.call("GET", "search", q=q, type="album", limit=10)["albums"]["items"]:
        artists = {norm(x["name"]) for x in a["artists"]}
        same_artist = any(x and x in norm(row["interpret"]) for x in artists) or "various artists" in artists
        if norm(a["name"]) == norm(row["album"]) and same_artist and a["total_tracks"] > 3:
            return a["id"]
    return None


def album_tracks(sp, album_id):
    out, offset = [], 0
    while True:
        page = sp.call("GET", f"albums/{album_id}/tracks", limit=50, offset=offset)
        if page is None:
            return None
        out += [[t["uri"], f'{norm(t["name"])}|{norm(t["artists"][0]["name"])}'] for t in page["items"]
                if t and t.get("is_playable", True)]
        offset += 50
        if not page.get("next"):
            return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("csv", nargs="?", default="soundtracky.csv")
    ap.add_argument("--client-id", default=os.environ.get("SPOTIFY_CLIENT_ID"))
    ap.add_argument("--na-album", type=int, default=0, metavar="N", help="nejvýš N skladeb z alba (výchozí: všechny)")
    ap.add_argument("--manual", action="store_true", help="adresu po přihlášení vložit ručně")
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
    wanted, missing = {}, []
    for n, row in enumerate(rows, 1):
        key = "|".join([row["spotify_id"], row["upc"], row["album"], row["interpret"]])
        if key not in cache:
            aid = find_album(sp, row)
            cache[key] = album_tracks(sp, aid) if aid else None
            save_json("spotify-cache.json", cache)
        tracks = cache[key]
        if not tracks:
            missing.append(row)
            continue
        wanted.setdefault(row["typ"], []).extend(tracks[:args.na_album or None])
        if n % 25 == 0:
            print(f"  alba {n}/{len(rows)}", flush=True)
    print(f"Na Spotify nalezeno {len(rows) - len(missing)}/{len(rows)} alb.")
    for r in missing:
        print(f'  chybí: {r["nazev"]} – {r["album"]} {r["odkaz"]}')
    for typ, tracks in wanted.items():
        lists = state.setdefault(typ, [])
        done_uri = {t[0] for p in lists for t in p["tracks"]}
        done_name = {t[1] for p in lists for t in p["tracks"]}
        new = []
        for uri, name in tracks:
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
