# Trakt → soundtracky na Spotify

Dva skripty v Pythonu 3.10+, bez dalších závislostí.

1. **Párování** (bez přihlášení). Export stáhneš na Traktu v Settings → Data.

       python3 match.py trakt-export.zip

   Vznikne `soundtracky.csv`. Soundtracky se hledají v MusicBrainz podle IMDb ID, zbytek na Deezeru
   podle názvu. Nejisté shody mají `pouzit=ne`; po kontrole je přepiš na `ano`.

2. **Playlisty** (Spotify Premium). Na https://developer.spotify.com/dashboard vytvoř aplikaci s Web API
   a Redirect URI `http://127.0.0.1:8888/callback`.

       python3 playlists.py soundtracky.csv --client-id TVOJE_CLIENT_ID

   Vytvoří soukromé playlisty pro filmy a seriály. Další spuštění přidá jen nové skladby.
   Volby: `--zeme CZ` (podle ní se vynechají nepřehratelné skladby), `--export skladby.csv` (jen seznam skladeb s odkazy, bez playlistů), `--dry-run`, `--na-album N`, `--manual` (přihlášení na jiném zařízení).

Export, CSV, cache i přihlašovací token jsou v `.gitignore`.
