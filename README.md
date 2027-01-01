# Bahnstrecke: verspätete Züge (ICE/IC)

Browsertool, das für eine wählbare Bahnstrecke (Startbahnhof → Zielbahnhof) alle
verspäteten **ICE/IC**-Fahrten in einem frei wählbaren Datumsbereich auflistet.
Es gibt zwei Varianten mit identischen Ergebnissen – eine Server-Variante und eine
eigenständige HTML-Datei, die per Doppelklick im Browser läuft.

**Direkt im Browser nutzbar:** <https://mactas.github.io/bahn-verspaetungen/>
(GitHub Pages, ohne Installation – Quelle ist dort Hugging Face).

## Schnellstart

**A) Eigenständige HTML-Datei** – kein Server, nichts zu installieren:

```bash
# einmalig erzeugen (Bahnhofsindex + gebündelte Bibliothek):
python3 webapp/build_stations.py 2026-10 2026-11
python3 webapp/standalone/build.py --rebuild-lib

xdg-open webapp/standalone/verspaetungen_browser.html
```

Die gebaute Datei wird nicht eingecheckt (siehe `.gitignore`), sondern lokal oder per
GitHub-Action erzeugt – der Bahnhofsindex kommt aus den Monatsdateien und die Bibliothek
wird gebündelt. Der Workflow `.github/workflows/build-artefakte.yml` (auch manuell startbar)
legt das Ergebnis als Artefakt `standalone-html` ab **und veröffentlicht es auf GitHub Pages**
(`mactas.github.io/bahn-verspaetungen/`). `.github/workflows/ci.yml` prüft bei jedem Push die
Syntax von Python und JavaScript.

**B) Server-Variante** – schneller bei großen Zeiträumen, nötig für die Mobilithek-Quelle:

```bash
pip install -r requirements.txt
cd webapp
python3 -m uvicorn app:app --host 0.0.0.0 --port 8000
# dann im Browser: http://localhost:8000/
```

Die Monatsdateien werden beim ersten Abruf automatisch von Hugging Face geladen und
unter `webapp/cache/` zwischengespeichert (nicht im Repository).

## Was das Tool kann

- **Eingabemaske** mit Autocomplete über ~5.250 Bahnhöfe (alle EVA-Nummern je Name,
  diakritik-unabhängig: „Koeln" findet „Köln Hbf")
- **Datumsbereich**, Mindestverspätung, Zugarten (ICE, IC, EC, ECE, RJ, RJX, FLX, NJ, EN, TGV)
- **Wertung** der Verspätung: `max(Ankunft, Abfahrt)`, `Ankunft am Ziel` oder `Abfahrt am Start`
- **Statistik-Karten** (Fahrten, gelistete Verspätungen, Ausfälle, Mittel/Median/P90/Max,
  Anteil ≤ 6 min), sortierbare Tabelle mit Soll-/Ist-Zeiten, Endziel, Hinweise
  (Ausfall, Ersatzzug, Zusatzhalt)
- **CSV-Export** der Ergebnisliste
- **Datenquellen-Umschalter**: Hugging Face (Standard, ohne Anmeldung, ab 2024-07) oder
  Mobilithek (Bahn-Vorhersage, 2021–2025, Login + freigegebenes Abonnement nötig)

## Datenquellen

| Quelle | Zeitraum | Zugang | Lizenz |
|---|---|---|---|
| **Hugging Face** – [piebro/deutsche-bahn-data](https://huggingface.co/datasets/piebro/deutsche-bahn-data) | 2024-07 … 2026-11, monatlich | keiner | CC BY 4.0 |
| **Mobilithek** – Offer `938616012299546624` (Bahn-Vorhersage) | 2021-09 … 2025, Jahres-Archive (~56 GB) | Mobilithek-Login + freigegebenes Abonnement | ODbL |

Die Daten stammen ursprünglich aus der DB Timetables-API; Zeitstempel sind deutsche
Ortszeit. Details, Schema und Grenzen: siehe [webapp/README.md](webapp/README.md) und
[docs/quellen.md](docs/quellen.md).

## Bedienung & Varianten

| Variante | Start | Wann |
|---|---|---|
| **Server** (`webapp/`) | `uvicorn app:app` → http://localhost:8000 | lange Zeiträume (Monatsdatei einmal laden, dann 1–2 s je Abfrage), Mobilithek |
| **Eigenständige HTML** (`webapp/standalone/`) | `verspaetungen_browser.html` öffnen | ohne Installation, für Zeiträume bis ~10 Tage |
| **GitHub Pages** | <https://mactas.github.io/bahn-verspaetungen/> | direkt im Browser, ohne Installation (nur Hugging Face) |

Im Browser gelesen wird per HTTP-Range-Requests (nur die Row-Groups, deren
Zeitstatistiken das Fenster überlappen). Gemessen: 1 Tag ≈ 15 MB/8 s, 3 Tage ≈ 38 MB/24 s,
7 Tage ≈ 58 MB/36 s, ein Monat ≈ 221 MB/95 s. Deshalb: im Browser bis ~10 Tage komfortabel,
längere Zeiträume über den Server.

Ausführliche Dokumentation:

- [webapp/README.md](webapp/README.md) – Server-Variante, API, Mobilithek-Anbindung
- [webapp/standalone/README.md](webapp/standalone/README.md) – eigenständige HTML-Version
- [docs/quellen.md](docs/quellen.md) – recherchierte Datenquellen, Fallstricke, Grenzen

## Repository-Aufbau

```
webapp/
  app.py                 FastAPI-Server (Job-Verwaltung, API-Endpunkte, CORS)
  core.py                Stationssuche, Monats-Download, DuckDB-Abfrage, Statistik
  mobilithek.py          Mobilithek-Anbindung (Login, Download, Normalisierung)
  static/index.html      Weboberfläche
  start.sh               Startskript
  build_stations.py      erzeugt stations.json (Bahnhofsindex)
  standalone/            eigenständige HTML-Version
    browser-core.js      Abfragelogik (Row-Group-Auswahl, Paaren, Statistik)
    template.html        Oberfläche der Einzeldatei
    build.py             baut verspaetungen_browser.html (+ JS-Bundle)
    selftest.mjs         Browser-Selbsttest (headless Chromium)
docs/
  quellen.md             Schema, Fallstricke, Grenzen der Datenquellen
.github/workflows/
  ci.yml                 Syntaxprüfung (Python + JavaScript)
  build-artefakte.yml    baut die Artefakte + GitHub-Pages-Deploy
requirements.txt         Python-Abhängigkeiten der Server-Variante
```

Nicht im Repository, weil generiert (oder zu groß):

| Datei | Größe | Erzeugen mit |
|---|---|---|
| `webapp/stations.json` | ~330 kB | `python3 webapp/build_stations.py` (erzeugt der Server auch selbst beim ersten Start) |
| `webapp/standalone/hyparquet.bundle.js` | ~186 kB | `python3 webapp/standalone/build.py --rebuild-lib` |
| `webapp/standalone/verspaetungen_browser.html` | ~400 kB | `python3 webapp/standalone/build.py` |
| `webapp/cache/` | bis ~700 MB | automatisch beim ersten Abruf |

## Zugangsdaten

Mobilithek-Zugangsdaten werden **nie gespeichert**: Sie werden pro Anfrage an den Server
geschickt, nur im Speicher für den OAuth2-Login verwendet und weder protokolliert noch auf
Platte geschrieben. Die Oberfläche hat dafür eigene Eingabefelder. Auf der gehosteten
Pages-Seite ist die Mobilithek-Quelle ausgeblendet (sie braucht den Server).

## Lizenz & Credits

Der Code steht unter der MIT-Lizenz (siehe [LICENSE](LICENSE)).

Datenrechte liegen bei den jeweiligen Anbietern:

- Hugging-Face-Datensatz: **CC BY 4.0** – Daten der Deutschen Bahn (Timetables-API),
  zusammengestellt von [piebro/deutsche-bahn-data](https://github.com/piebro/deutsche-bahn-data)
- Mobilithek-Datensatz: **ODbL** – Credits: Bahn-Vorhersage, Deutsche Bahn, OpenStreetMap,
  Trainline, DELFI
- Parquet-Reader im Browser: [hyparquet](https://github.com/hyparam/hyparquet) (MIT)
