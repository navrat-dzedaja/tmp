#!/usr/bin/env python3
"""Trakt export -> skladby.csv: skladby podle filmu/seriálu s odkazy na Spotify a YouTube.

Zdroje: oficiální alba (soundtracky.csv z match.py) a veřejné fanouškovské playlisty na Spotify.
Na účtu nic nevytváří.
"""
import argparse, collections, csv, os, re, urllib.parse
from pathlib import Path

import match, playlists as P

MARK = re.compile(r"soundtrack|\bost\b|\bsongs?\b|\bmusic\b|\bscore\b|playlist|hudba|pisnicky", re.I)
STRONG = re.compile(r"soundtrack|\bost\b|\bscore\b", re.I)
BAD = re.compile(r"inspired|vibes?|\bedits?\b|bangers|\bbest\b|cover|karaoke|lo-?fi|slowed|sped|remix|piano|"
                 r"similar|\blike\b|reminds?|trailer|podcast|audiobook|fan ?made|favou?rites?|unreleased|\bgame\b", re.I)
OK = match.FILLER | set("""all every full entire whole ultimate song seasons s show shows playlist featured heard with
plus max showtime starz peacock paramount cbs nbc abc cw canal channel 4 itv sky appletv full complete list tracks
hudba pisnicky z serialu filmu us it is this has are ost series original now current updated""".split())
PER_TITLE = 3


def core(s):
    w = match.words(s)
    return w[1:] if len(w) > 1 and w[0] in ("the", "a", "an") else w


def fits(name, t):
    """Název playlistu = název titulu + jen obecná slova (sezony, soundtrack, HBO...)."""
    want, got = core(t["nazev"]), core(name)
    if not want or BAD.search(name) and not BAD.search(t["nazev"]):
        return False
    pos = next((i for i in range(len(got) - len(want) + 1) if got[i:i + len(want)] == want), None)
    if pos is None:
        return False
    rest = got[:pos] + got[pos + len(want):]
    other = {"movie", "film", "filmu"} if t["typ"] == "serial" else \
            {"season", "seasons", "series", "tv", "show", "episode", "ep", "serialu"}
    if other & set(rest):
        return False
    for w in rest:
        if re.fullmatch(r"(19|20)\d\d", w):
            if t["typ"] == "film" and t["rok"] and abs(int(w) - t["rok"]) > 1:
                return False
        elif re.fullmatch(r"[ivx]+", w) or w.isdigit() and t["typ"] == "film":  # jiný díl, např. Lupin III
            return False
        elif w not in OK and not re.fullmatch(r"s?\d+(e\d+)?", w):
            return False
    # Jednoslovný název (Upgrade, After...) potřebuje jasnější označení než "playlist" nebo "songs".
    return bool((STRONG if len(want) == 1 else MARK).search(name))


def weak(p, t):
    """Podezřelý playlist: na film moc dlouhý, nebo mu chybí člen z názvu (The Get Out x Get Out)."""
    w = match.words(t["nazev"])
    return (t["typ"] == "film" and len(p["songs"]) > 100
            or w[0] in ("the", "a", "an") and len(w) < 4 and " ".join(w) not in " ".join(match.words(p["name"])))


def total(p):
    return ((p.get("items") or p.get("tracks") or {}).get("total")) or 0


def fan_playlists(sp, t, market):
    items = sp.call("GET", "search", q=f'{t["nazev"]} soundtrack', type="playlist", limit=10,
                    market=market)["playlists"]["items"]
    good = [p for p in items if p and 5 <= total(p) <= 600 and fits(p["name"], t)]
    out = []
    for p in good[:PER_TITLE]:
        songs, offset = [], 0
        while True:
            page = sp.call("GET", f'playlists/{p["id"]}/items', limit=50, offset=offset, market=market)
            for i in (page or {}).get("items", []):
                x = i.get("item") or i.get("track")
                if x and x.get("type") == "track" and x.get("artists") and x.get("is_playable", True) \
                        and not x.get("is_local"):
                    songs.append([x["uri"], f'{P.norm(x["name"])}|{P.norm(x["artists"][0]["name"])}', x["name"],
                                  ", ".join(a["name"] for a in x["artists"])])
            offset += 50
            if not page or not page.get("next"):
                break
        out.append({"id": p["id"], "name": p["name"], "songs": songs})
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("zip")
    ap.add_argument("--soundtracky", help="CSV z match.py")
    ap.add_argument("--client-id", default=os.environ.get("SPOTIFY_CLIENT_ID"), required=not os.environ.get("SPOTIFY_CLIENT_ID"))
    ap.add_argument("--zeme", default="CZ")
    ap.add_argument("-o", "--out", default="skladby.csv")
    ap.add_argument("--typ", choices=["film", "serial"])
    ap.add_argument("--limit", type=int, help="jen prvních N titulů (zkouška)")
    args = ap.parse_args()
    titles = [t for t in match.load_titles(args.zip) if not args.typ or t["typ"] == args.typ][:args.limit]
    same_name = collections.Counter((t["typ"], *core(t["nazev"])) for t in titles)
    sp = P.Spotify(args.client_id, "spotify-token.json", True)
    fan_file, album_file = "fan-cache.json", "spotify-cache.json"
    fans, albums = P.load_json(fan_file, {}), P.load_json(album_file, {})
    by_title = collections.defaultdict(list)
    if args.soundtracky:
        for r in csv.DictReader(Path(args.soundtracky).read_text(encoding="utf-8-sig").splitlines()):
            if r["pouzit"] == "ano" and r["album"]:
                by_title[r["typ"], r["nazev"], r["rok"]].append(r)
    titles.sort(key=lambda t: t["typ"] != "serial")  # seriály první, kvůli denní kvótě
    out, empty, pending = [], [], []
    try:
        for n, t in enumerate(titles, 1):
            waiting = False
            songs = {}  # klíč skladby -> [uri, název, interpret, zdroje, je na oficiálním albu, jen slabé zdroje]
            def add(track, source, official, is_weak=False):
                s = songs.setdefault(track[1], [track[0], track[2], track[3], [], False, True])
                if source not in s[3]:
                    s[3].append(source)
                s[4] |= official
                s[5] &= is_weak
            for r in by_title[t["typ"], t["nazev"], str(t["rok"])]:
                key = "|".join([r["spotify_id"], r["upc"], r["album"], r["interpret"]])
                if key not in albums:
                    try:
                        albums[key] = P.find_tracks(sp, r, args.zeme)
                    except P.Quota:
                        waiting = True
                for track in albums.get(key) or []:
                    add(track, f'album: {r["album"]}', True)
            key = f'{t["typ"]}|{t["nazev"]}|{t["rok"]}'
            if key not in fans:
                try:
                    fans[key] = fan_playlists(sp, t, args.zeme)
                except P.Quota:
                    waiting = True
            for p in fans.get(key, []):
                if not fits(p["name"], t):
                    continue
                for track in p["songs"]:
                    add(track, f'playlist: {p["name"]} https://open.spotify.com/playlist/{p["id"]}', False, weak(p, t))
            ambiguous = len(core(t["nazev"])) < 2 or same_name[(t["typ"], *core(t["nazev"]))] > 1
            for uri, name, artist, sources, official, only_weak in songs.values():
                sure = "vysoka" if official or len(sources) > 1 and not (ambiguous or only_weak) else \
                       "nizka" if only_weak or ambiguous and len(sources) == 1 else "stredni"
                q = urllib.parse.urlencode({"q": f"{artist} {name}"})
                out.append([t["typ"], t["nazev"], t["rok"], name, artist, sure, len(sources),
                            "https://open.spotify.com/track/" + uri.split(":")[-1],
                            "https://music.youtube.com/search?" + q, " ; ".join(sources)])
            if waiting:
                pending.append(t)
            elif not songs:
                empty.append(t)
            if n % 20 == 0:
                P.save_json(fan_file, fans)
                P.save_json(album_file, albums)
                print(f"  {n}/{len(titles)}", flush=True)
    finally:
        P.save_json(fan_file, fans)
        P.save_json(album_file, albums)
    out.sort(key=lambda r: (r[0], r[1].lower(), r[2] or 0))
    head = ["typ", "nazev", "rok", "skladba", "interpret", "jistota", "zdroju", "spotify", "youtube_hledani", "zdroje"]
    with open(args.out, "w", newline="", encoding="utf-8-sig") as f:
        csv.writer(f).writerows([head, *out])
    with open(Path(args.out).with_name("nenalezeno.csv"), "w", newline="", encoding="utf-8-sig") as f:
        csv.writer(f).writerows([["typ", "nazev", "rok"], *([t["typ"], t["nazev"], t["rok"]] for t in empty)])
    if pending:
        print(f"Kvóta Spotify došla: {len(pending)} titulů ještě není úplných. Spusť skript znovu zítra, naváže.")
    for typ in ("film", "serial"):
        have = {(r[1], r[2]) for r in out if r[0] == typ}
        print(f'{typ}: skladby u {len(have)}/{sum(t["typ"] == typ for t in titles)} titulů, '
              f'řádků {sum(r[0] == typ for r in out)}', dict(collections.Counter(r[5] for r in out if r[0] == typ)))


if __name__ == "__main__":
    main()
