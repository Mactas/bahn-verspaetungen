# Eigenständige HTML-Version (Browsertool ohne Server)

`verspaetungen_browser.html` ist eine **einzelne Datei, die per Doppelklick** im Browser
läuft (`file://`, kein Webserver, keine Installation). Sie beantwortet dieselbe Frage wie
die Server-Version: *Welche ICE/IC-Fahrten hatten zwischen Bahnhof A und Bahnhof B in
einem Datumsbereich Verspätung?*

## Erzeugen und öffnen

Die Datei ist ein Build-Erzeugnis und nicht im Repository (siehe `.gitignore`):

```bash
# Bahnhofsindex (~330 kB, einmalig)
python3 webapp/build_stations.py 2026-10 2026-11

# Bibliotheken bündeln, Formular-Vorlage laden + HTML bauen (braucht node/npm)
python3 webapp/standalone/build.py --rebuild-lib

xdg-open webapp/standalone/verspaetungen_browser.html
```

Alternativ erzeugt der Server `stations.json` beim ersten Start selbst. Der Workflow
`.github/workflows/build-artefakte.yml` baut die Datei (auch manuell startbar), legt sie
als Artefakt `standalone-html` ab und veröffentlicht sie auf GitHub Pages:
<https://mactas.github.io/bahn-verspaetungen/>. Auf der gehosteten Seite ist die
Mobilithek-Quelle ausgeblendet (sie braucht den lokalen Server, kein CORS).

Voraussetzung: Internetzugang zu `huggingface.co` (Datenquelle). Alles andere – Bibliothek,
Bahnhofsliste, Logik – steckt in der Datei.

## Wie es funktioniert

| Baustein | Umsetzung |
|---|---|
| Parquet lesen | [hyparquet](https://github.com/hyparam/hyparquet) + `hyparquet-compressors` (MIT), per esbuild gebündelt und inline eingebettet (≈186 kB) |
| Daten | direkt aus `huggingface.co/datasets/piebro/deutsche-bahn-data/.../data-YYYY-MM.parquet` |
| Übertragung | **HTTP-Range-Requests**: gelesen werden nur die Row-Groups, deren Zeitstatistiken das Fenster überlappen, und davon nur 17 der 23 Spalten |
| Bahnhöfe | 5.255 Namen mit allen EVA-Nummern, inline (≈166 kB) |
| Rechnen | vollständig lokal im Browser; Joinen der Halte über `id` ohne Haltenummer (`ride_key`), Verspätung = `*_change_time − *_planned_time` |
| Fahrgastrechte | `pdf-lib` (MIT, inline) füllt das DB-Formular 2025; Vorlage beim Bauen per `fgform.py` geladen und als base64 eingebettet; Personendaten im Cookie/localStorage (`fahrgastrechte.js`) |

### Datenquelle wählen

Die Oberfläche hat einen Umschalter **Datenquelle**:

| Quelle | Läuft | Zugang | Zeitraum |
|---|---|---|---|
| **Hugging Face** (Standard) | direkt im Browser (Range-Requests) | keiner | 2024-07 … 2026-11 |
| **Mobilithek / Bahn-Vorhersage** | über den Server (`uvicorn app:app`, CORS) | Mobilithek-Login + freigegebenes Abonnement | 2021 … 2025 |

Die Mobilithek-API sendet **keine CORS-Header** – ein reiner Browser-Aufruf ist deshalb nicht
möglich; die HTML-Datei nutzt für diese Quelle den Server. Die Server-Adresse ist im Feld
„Server-Adresse“ einstellbar (Standard `http://localhost:8000`). Zugangsdaten werden nur pro
Anfrage übertragen und **nicht gespeichert** (weder in der Datei noch im Server).

### Datenmengen (gemessen, 1 Gbit/s-Anbindung)

| Zeitraum | Row-Groups | geladen | Dauer |
|---|---|---|---|
| 1 Tag | 8 | ≈15 MB | ≈8 s |
| 3 Tage | 16 | ≈38 MB | ≈24 s |
| 7 Tage | 28 | ≈58 MB | ≈36 s |
| 4 Wochen | 118 (alle) | ≈221 MB | ≈95 s |

Deshalb: **im Browser bis ~10 Tage komfortabel**. Bei größeren Zeiträumen warnt die Seite
vorab und bietet einen Abbrechen-Knopf; für lange Zeiträume ist die Server-Version besser
(sie lädt die Monatsdatei einmal und hält sie im Plattencache).

## Vor- und Nachteile gegenüber der Server-Version

**Vorteile**
- Keine Installation, kein Python, kein laufender Prozess – eine Datei weitergeben reicht.
- Läuft auch auf fremden Rechnern, in Firmennetzen ohne Serverrechte, im Offline-Modus
  für die Monate, die der Browser schon zwischengespeichert hat (HTTP-Cache).
- Identische Ergebnisse: alle 6 Testfälle (inkl. Monatswechsel, Ausfälle, verschiedene
  Wertungen) liefern Zug für Zug dieselbe Liste wie `core.py`.

**Nachteile**
1. **Kein Plattencache.** Der Server lädt `data-YYYY-MM.parquet` **einmal** (60–380 MB) und
   fragt danach in 1–2 s ab. Der Browser holt bei jeder neuen Abfrage die Range-Häppchen
   erneut (der normale HTTP-Cache greift für Range-Requests nur begrenzt).
2. **Langsamer bei großen Zeiträumen.** Siehe Tabelle: ein Monat dauert ~1,5 min gegenüber
   ~2 s im Server-Modus.
3. **Mehr Speicher/CPU im Browser.** Die Dekompression (ZSTD) läuft in JavaScript; ein
   Monat braucht ~280 MB RAM im Tab.
4. **Abhängigkeit von CORS.** Hugging Face muss Range-Requests mit
   `Access-Control-Allow-Origin` erlauben (derzeit der Fall, auch für `file://` mit
   Origin `null`). Ändert der Hoster das, bricht die HTML-Version – die Server-Version
   ist davon unabhängig.
5. **Bibliothek eingefroren.** Die eingebettete hyparquet-Version ist fest; ein Update
   braucht einen neuen Build (`build.py --rebuild-lib`).
6. **Kein Teilen von Ergebnissen über eine URL**, keine Mehrbenutzer-/Server-Logs.
7. **Mobilithek nur über den Server** (kein CORS bei Mobilithek).

## Neu bauen

```bash
python3 webapp/standalone/build.py            # nutzt vorhandene Bundles
python3 webapp/standalone/build.py --rebuild-lib   # lädt hyparquet + pdf-lib neu
```

`build.py` bündelt `hyparquet` + `hyparquet-compressors` und `pdf-lib` per esbuild
(node/npm nötig), holt die DB-Formular-Vorlage über `../fgform.py`, liest
`../stations.json`, `browser-core.js` und `../static/fahrgastrechte.js` und schreibt
`verspaetungen_browser.html` (~1 MB, weil pdf-lib und die Vorlage inline stecken).

## Selbsttest

`selftest.mjs` startet ein headless-Chromium, öffnet die HTML per `file://`, prüft
Bahnhofssuche, führt eine Abfrage aus und vergleicht die Statistik-Karten:

```bash
node webapp/standalone/selftest.mjs
# meta hint: Daten verfügbar: 2024-07 bis 2026-11 …
# cards: 79 Fahrten / 76 gelistet / 1 ausgefallen / 18.4 min / 8 min / 45 min / 93 min / 42.3 %
```

## Dateien

| Datei | Zweck |
|---|---|
| `verspaetungen_browser.html` | **fertige Einzeldatei** (Build-Erzeugnis, ≈1 MB) |
| `browser-core.js` | Abfragelogik (Row-Group-Auswahl, Zeilen lesen, Paaren, Statistik) |
| `template.html` | Oberfläche (wird mit den Inline-Blöcken befüllt) |
| `build.py` | Build-Skript |
| `hyparquet.bundle.js` | gebündelte Parquet-Bibliothek (Build-Erzeugnis, global `HY`) |
| `../static/pdf-lib.bundle.js` | PDF-Bibliothek (Build-Erzeugnis, global `PDFLib`) |
| `../static/fahrgastrechte.js` | Formular ausfüllen (gemeinsam mit der Server-Variante) |
| `../fgform.py` | lädt die DB-Formular-Vorlage (~92 kB, nicht im Repo) beim Bauen |
| `selftest.mjs` | Browser-Selbsttest (headless Chromium) |
