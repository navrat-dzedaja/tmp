#!/usr/bin/env python3
"""Trakt export (ZIP) -> soundtracky.csv. Bez přihlášení, jen standardní knihovna.

1. MusicBrainz: soundtracky navázané na IMDb ID (spolehlivé).
2. Deezer: hledání podle názvu pro zbytek (přísná shoda, jinak pouzit=ne).
"""
import argparse, csv, json, re, sys, time, unicodedata, zipfile
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

UA = "trakt-soundtracks/1.0"
COLUMNS = ["pouzit", "typ", "nazev", "rok", "prehrani", "hodnoceni", "album", "interpret",
           "rok_alba", "skladeb", "zdroj", "jistota", "spotify_id", "upc", "odkaz"]
MARKER = re.compile(r"soundtrack|\bost\b|\bscore\b|music (from|by|for|inspired)|songs from|"
                    r"motion picture|(film|movie|series|television|tv) (music|series)|bande originale|colonna sonora", re.I)
BAD = re.compile(r"tribute|karaoke|cover(s|ed)?\b|inspired by|as made famous|piano version|lullab|lo-?fi|"
                 r"8-?bit|remix|ringtone|slowed|sped|music box|performed by|re-?record|instrumental version|audiobook", re.I)
# Slova, která smějí v názvu alba zbýt po odebrání názvu filmu/seriálu.
FILLER = set("""a an and the of from for by to in on original motion picture film movie soundtrack soundtracks ost score
music songs series television tv netflix amazon prime hbo apple hulu disney bbc fx showtime limited official deluxe
expanded edition extended version complete remastered anniversary season seasons vol volume part pt ep episode
theme themes selections more album collection recording""".split())


class Http:
    """GET s cache na disku, rozestupy mezi dotazy a opakováním."""
    def __init__(self, path):
        self.path, self.last = Path(path), {}
        self.cache = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.dirty = 0

    def get(self, url, gap):
        if url in self.cache:
            return self.cache[url]
        host = urllib.parse.urlsplit(url).netloc
        for attempt in range(15):
            time.sleep(max(0, self.last.get(host, 0) + gap - time.monotonic()))
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = json.load(r)
                if isinstance(data, dict) and data.get("error", {}) and data["error"].get("code") == 4:
                    raise OSError("Deezer: limit dotazů")
                break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    data = {}
                    break
                err = e
            except (OSError, ValueError) as e:
                err = e
            finally:
                self.last[host] = time.monotonic()
            time.sleep(min(2 ** attempt, 30))
        else:
            raise SystemExit(f"Nepodařilo se stáhnout {url}: {err}\nSpusť skript znovu, naváže.")
        self.cache[url] = data
        self.dirty += 1
        if self.dirty >= 10:
            self.save()
        return data

    def save(self):
        self.path.write_text(json.dumps(self.cache))
        self.dirty = 0


def load_titles(path):
    titles = {}
    with zipfile.ZipFile(path) as z:
        def rows(pattern):
            for n in sorted(z.namelist()):
                if re.fullmatch(pattern, Path(n).name):
                    yield from json.loads(z.read(n))
        ratings = {(k, r[k]["ids"]["trakt"]): r["rating"]
                   for k in ("movie", "show") for r in rows(rf"ratings-{k}s(-\d+)?\.json")}
        for k in ("movie", "show"):
            for r in rows(rf"watched-{k}s(-\d+)?\.json"):
                m = r[k]
                key = (k, m["ids"]["trakt"])
                titles[key] = {"typ": "film" if k == "movie" else "serial", "nazev": m["title"],
                               "rok": m["year"], "prehrani": r["plays"], "hodnoceni": ratings.get(key, ""),
                               "imdb": m["ids"].get("imdb")}
    return list(titles.values())


def words(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s.replace("&", " and ").replace("'", "")).split()


def mb(http, path):
    return http.get("https://musicbrainz.org/ws/2/" + path, 1.1)


def musicbrainz_groups(http, titles):
    ids = sorted({t["imdb"] for t in titles if t["imdb"]})
    found = {}
    for i in range(0, len(ids), 80):
        q = "&".join("resource=" + urllib.parse.quote(f"https://www.imdb.com/title/{x}/", safe="")
                     for x in ids[i:i + 80])
        data = mb(http, f"url?{q}&inc=release-group-rels&fmt=json")
        for u in data.get("urls", [data] if data.get("resource") else []):
            imdb = re.search(r"tt\d+", u["resource"]).group()
            for r in u.get("relations", []):
                g = r.get("release_group")
                if g:
                    found.setdefault(imdb, {})[g["id"]] = g
    return found


def album_from_group(http, gid):
    """Vybere vydání skupiny; přednost má to s odkazem na Spotify."""
    data = mb(http, f"release?release-group={gid}&inc=url-rels+artist-credits+release-groups+media&fmt=json&limit=100")
    best = None
    for r in data.get("releases", []):
        if "Soundtrack" not in r["release-group"].get("secondary-types", []) or r.get("status") == "Bootleg":
            continue
        links = " ".join(x["url"]["resource"] for x in r.get("relations", []) if not x.get("ended"))
        sp = re.search(r"open\.spotify\.com/album/(\w{22})", links)
        dz = re.search(r"deezer\.com/(?:\w\w/)?album/(\d+)", links)
        a = {"album": r["title"], "interpret": "".join(c["name"] + c.get("joinphrase", "") for c in r["artist-credit"]),
             "rok_alba": (r["release-group"].get("first-release-date") or "")[:4],
             "skladeb": sum(m.get("track-count", 0) for m in r.get("media", [])),
             "spotify_id": sp.group(1) if sp else "", "upc": r.get("barcode") or "",
             "odkaz": f"https://open.spotify.com/album/{sp.group(1)}" if sp
                      else f"https://www.deezer.com/album/{dz.group(1)}" if dz
                      else f"https://musicbrainz.org/release-group/{gid}"}
        rank = (bool(sp), bool(dz), bool(a["upc"]))
        if best is None or rank > best[0]:
            best = (rank, a)
    return best


def deezer_search(http, t):
    want = words(t["nazev"])
    if not want:
        return []
    out = {}
    for q in (f'{t["nazev"]} soundtrack', f'{t["nazev"]} original'):
        data = http.get("https://api.deezer.com/search/album?limit=25&q=" + urllib.parse.quote(q), 0.12)
        for a in data.get("data", []):
            title = a["title"]
            got = words(title)
            if a["nb_tracks"] < 4 or BAD.search(title) or not MARKER.search(title):
                continue
            pos = next((i for i in range(len(got) - len(want) + 1) if got[i:i + len(want)] == want), None)
            if pos is None:
                continue
            rest = got[:pos] + got[pos + len(want):]
            years = [int(w) for w in rest if re.fullmatch(r"(19|20)\d\d", w)]
            extra = [w for w in rest if w not in FILLER and not re.fullmatch(r"\d+|[ivx]+|s\d+", w)]
            if extra:
                continue
            d = http.get(f"https://api.deezer.com/album/{a['id']}", 0.12)
            year = int((d.get("release_date") or "0")[:4])
            numbered = [w for w in rest if re.fullmatch(r"\d|[ivx]+", w)]
            if t["typ"] == "film":
                sure = t["rok"] and abs(year - t["rok"]) <= 1 and not numbered
            else:
                sure = (t["rok"] and t["rok"] - 1 <= year <= t["rok"] + 15 and len(want) > 1
                        and not re.search(r"motion picture|film|movie", title, re.I))
            if years and t["rok"] not in years and t["typ"] == "film":
                sure = False
            key = " ".join(w for w in got if w not in ("the", "a"))
            c = {"album": title, "interpret": a["artist"]["name"], "rok_alba": year or "", "skladeb": a["nb_tracks"],
                 "spotify_id": "", "upc": d.get("upc", ""), "odkaz": f"https://www.deezer.com/album/{a['id']}",
                 "zdroj": "Deezer", "jistota": "stredni" if sure else "nizka", "pouzit": "ano" if sure else "ne"}
            if key not in out or (sure and out[key]["pouzit"] == "ne"):
                out[key] = c
    res = sorted(out.values(), key=lambda c: c["pouzit"] != "ano")
    sure = [c for c in res if c["pouzit"] == "ano"]
    if t["typ"] == "film":
        sure = sure[:2]
    return sure or res[:2]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("zip", help="export z Traktu")
    ap.add_argument("-o", "--out", default="soundtracky.csv")
    ap.add_argument("--cache", default="cache.json")
    args = ap.parse_args()
    http = Http(args.cache)
    titles = load_titles(args.zip)
    print(f"Titulů: {len(titles)}")
    groups = musicbrainz_groups(http, titles)
    rows, missing = [], []
    for n, t in enumerate(titles, 1):
        albums = []
        for gid in groups.get(t["imdb"], {}):
            hit = album_from_group(http, gid)
            if hit:
                rank, a = hit
                usable = any(rank)
                albums.append(a | {"zdroj": "MusicBrainz", "jistota": "vysoka", "pouzit": "ano"} if usable else
                              a | {"zdroj": "MusicBrainz", "jistota": "vysoka (jen podle nazvu)", "pouzit": "ano"})
        albums = albums or deezer_search(http, t)
        if not albums:
            missing.append(t)
        rows += [{**t, **a} for a in albums]
        if n % 50 == 0:
            print(f"  {n}/{len(titles)}", flush=True)
    http.save()
    rows.sort(key=lambda r: (r["pouzit"] != "ano", r["typ"], r["nazev"]))
    with open(args.out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
        for t in sorted(missing, key=lambda t: (t["typ"], t["nazev"])):
            w.writerow({k: t.get(k, "") for k in COLUMNS} | {"pouzit": "ne", "jistota": "nenalezeno"})
    for typ in ("film", "serial"):
        total = {(t["nazev"], t["rok"]) for t in titles if t["typ"] == typ}
        for label, cond in (("MusicBrainz", lambda r: r["zdroj"] == "MusicBrainz"),
                            ("Deezer jisté", lambda r: r["zdroj"] == "Deezer" and r["pouzit"] == "ano"),
                            ("ke kontrole", lambda r: r["pouzit"] == "ne")):
            hit = {(r["nazev"], r["rok"]) for r in rows if r["typ"] == typ and cond(r)}
            print(f"{typ}: {label} {len(hit)}/{len(total)}")
    used = [r for r in rows if r["pouzit"] == "ano"]
    print(f"Alb k použití: {len(used)}, skladeb cca {sum(int(r['skladeb'] or 0) for r in used)}")


if __name__ == "__main__":
    main()
