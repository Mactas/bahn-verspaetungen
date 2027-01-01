# DB Verspätungsfinder

Browsertool, das für eine wählbare Bahnstrecke (Startbahnhof → Zielbahnhof) alle
verspäteten **ICE/IC**-Fahrten in einem frei wählbaren Datumsbereich auflistet.

Es gibt zwei Varianten mit identischen Ergebnissen:

| Variante | Start | Wann |
|---|---|---|
| **Server** (dieser Ordner) | `./start.sh` → http://localhost:8000 | lange Zeiträume, beste Geschwindigkeit (Monatsdatei einmal laden, dann 1–2 s je Abfrage) |
| **Eigenständige HTML** (`standalone/`) | `verspaetungen_browser.html` doppelklicken | ohne Server/Installation, für Zeiträume bis ~10 Tage |

## Start

```bash
cd webapp
python3 -m uvicorn app:app --host 0.0.0.0 --port 8000
# dann im Browser: http://localhost:8000/
```

Beim ersten Abruf eines Monats wird die zugehörige Parquet-Datei (~60–380 MB) von
Hugging Face geladen und unter `webapp/cache/` zwischengespeichert. Weitere Abfragen
auf denselben Monat sind danach lokal und dauern 1–2 s.

## Bedienung

| Feld | Bedeutung |
|---|---|
| Startbahnhof / Zielbahnhof | Autocomplete über ~5.250 Bahnhöfe (inkl. aller EVA-Nummern je Name) |
| Von / Bis Datum | Zeitraum; es zählt die **geplante Abfahrt** am Startbahnhof (deutsche Ortszeit) |
| Mindestverspätung | Filter für die Liste (Standard 60 min) |
| Wertung | `max(Ankunft, Abfahrt)`, `Ankunft am Ziel` oder `Abfahrt am Start` |
| Zugarten | ICE, IC, EC, ECE, RJ, RJX, FLX, NJ, EN, TGV |
| auch ausgefallene Halte | Ausfälle (Ankunft oder Abfahrt `canceled`) mit auflisten |

Ergebnis: Statistik-Karten (Fahrten, gelistete Verspätungen, Ausfälle, Mittel/Median/P90/Max,
Anteil ≤ 6 min), sortierbare Tabelle mit Soll-/Ist-Zeiten, Verspätung in Minuten,
Endziel und Hinweisen (Ausfall, Ersatzzug, Zusatzhalt) sowie **CSV-Export**.

## Oberfläche

Angelehnt an das Erscheinungsbild der Deutschen Bahn: weiße Flächen, DB-Rot (`#f01414`)
für Aktionen und Akzente, dunkle Typografie auf hellem Grund, eckige Karten mit feinen
Rahmen. Der Kopfbereich zeigt ein DB-Signet neben dem Namen **DB Verspätungsfinder**.

## Datenquelle wählen (Hugging Face / Mobilithek)

Die Oberfläche hat einen Umschalter **Datenquelle**. Standard bleibt Hugging Face.

| | Hugging Face (Standard) | Mobilithek (Bahn-Vorhersage) |
|---|---|---|
| Zeitraum | 2024-07 … 2026-11 | **2021-09 … 2025** (Jahres-Archive) |
| Zugang | keine Anmeldung | Mobilithek-Login **+ freigegebenes Abonnement** |
| Daten-Schema | eine Zeile pro Halt (Ankunft + Abfahrt) | ein Haltereignis (`is_arrival`), 6 Spalten mehr |
| Lizenz | CC BY 4.0 | ODbL |

### Mobilithek-Anbindung (`mobilithek.py`)

1. **Login:** OAuth2-Password-Grant gegen Keycloak (`https://mobilithek.info/auth/realms/MDP/…`,
   Client `Platform`) → Bearer-Token (1 h). Zugangsdaten werden **nur im Speicher** gehalten,
   nie protokolliert, nie auf Platte geschrieben (auch nicht im Job-Objekt).
2. **Angebot** `938616012299546624` (Bahn-Vorhersage, NON_PUBLIC) → `contentData` liefert die
   Jahres-Archive `2021.tar` … `2025.tar`, zusammen ~56 GB.
3. **Download** über `/mdp-api/mdp-msa-files/v1/aux/<offerId>/<datei>` (Header `Authorization`
   und `Accept: */*` – ohne den zweiten Header kommt 406).
4. **Normalisierung:** das Tar wird streamend entpackt, jeder Tag mit dem Parser-Schema
   (`is_final`, `is_arrival`, `is_cancelled`, `delay` in Sekunden) in das interne Schema
   umgeschrieben (Ankunft/Abfahrt je `trip_id`+`stop_sequence` zusammengeführt) und monatsweise
   als `cache/mobilithek/mob-YYYY-MM.parquet` abgelegt. Danach läuft `core.py` unverändert.
5. **Haltestellen:** `stop_id` → EVA über das **öffentliche** Angebot `940263406913355776`
   (`stops.parquet`, frei abrufbar) – inkl. Historie umbenannter Haltestellen.

**Wichtig – Freigabe nötig:** Das Angebot ist `NON_PUBLIC` mit `providerApprovalRequired: true`.
Der Datei-Endpunkt antwortet ohne freigegebenes Abonnement mit **403 `Permission denied file …`**.
Das Tool zeigt dann in der Oberfläche eine klare Anleitung: als Bestellmanager einer Organisation
auf der Angebotsseite „Abonnieren“ beantragen und die Freigabe durch Bahn-Vorhersage abwarten.
GET `/api/mobilithek/status` prüft Login + Freigabe und listet die Archive.

**CORS:** Die Mobilithek-API sendet keine CORS-Header, deshalb läuft diese Quelle immer über
den Server (die Standalone-HTML nutzt dafür den Server, einstellbar über „Server-Adresse“).

## Datenquelle (Hugging Face)

`https://huggingface.co/datasets/piebro/deutsche-bahn-data` → `monthly_processed_data/data-YYYY-MM.parquet`

- Lizenz **CC BY 4.0**, Daten der Deutschen Bahn (Timetables-API), monatliche Dateien
  ab `2024-07` bis `2026-11` (29 Dateien).
- Alle Zeitstempel in **deutscher Ortszeit** (Europe/Berlin), keine UTC-Umrechnung.
- Eine Zeile pro Haltereignis; `delay_in_min` ist minutengenau.
- Verfügbarkeit: `GET /api/meta` liefert die vorhandenen Monate.

### Wie die Strecke gebildet wird

1. Für Start- und Zielbahnhof werden **alle** EVA-Nummern des Namens verwendet
   (z. B. Berlin Hauptbahnhof: `08011160`, `08089021`, `08098160`).
2. Abfahrten am Start (`departure_planned_time` im Zeitraum) und Ankünfte am Ziel
   werden über den Fahrtenschlüssel verbunden:
   `ride_key = id ohne Haltenummer`, z. B. `-3994803738459763974-2611020649-3` → `-3994803738459763974-2611020649`.
3. Das Ziel muss **nach** dem Start liegen (`train_line_station_num` Start < Ziel) –
   so zählen nur Fahrten in der richtigen Richtung.
4. Verspätung = `departure_change_time − departure_planned_time` bzw.
   `arrival_change_time − arrival_planned_time` (Minuten, negative Werte = verfrüht).

## API

| Methode | Pfad | Beschreibung |
|---|---|---|
| `GET` | `/` | Weboberfläche |
| `GET` | `/api/meta` | verfügbare Monate, gecachte Monate, Zugarten, Quellen |
| `GET` | `/api/stations?q=...&limit=25` | Bahnhofssuche |
| `POST` | `/api/query` | Abfrage starten → `{job_id}` |
| `GET` | `/api/job/{id}` | Fortschritt (`progress`, `message`, `status`) |
| `GET` | `/api/job/{id}/result` | Ergebnis (JSON) |
| `POST` | `/api/mobilithek/status` | Mobilithek-Login + Freigabe prüfen |
| `GET` | `/api/fahrgastrechte/vorlage` | offizielles DB-Formular als PDF |

Beispiel:

```bash
curl -s -X POST http://localhost:8000/api/query -H 'Content-Type: application/json' -d '{
  "from_station":"Frankfurt (Main) Hbf","to_station":"Berlin Hauptbahnhof",
  "start_date":"2026-11-01","end_date":"2026-11-30",
  "train_types":["ICE","IC"],"min_delay":5,"include_cancelled":false,"measure":"max"}'
```

## Variante „Eigenständige HTML“ (`standalone/`)

`standalone/verspaetungen_browser.html` ist eine einzelne Datei, die per Doppelklick im
Browser läuft – ohne Server, ohne Python. Sie liest die Parquet-Dateien direkt von
Hugging Face (HTTP-Range-Requests mit hyparquet, eingebettet) und rechnet lokal.

* **Gleichwertig:** identische Ergebnisse wie der Server (6 Testfälle inkl. Monatswechsel,
  Ausfälle und verschiedene Wertungen Zug für Zug verglichen).
* **Grenze:** kein Plattencache – pro Abfrage werden nur die betroffenen Parquet-Blöcke
  geladen (≈15 MB/Tag). 1 Tag ≈8 s, 3 Tage ≈24 s, 7 Tage ≈36 s, voller Monat ≈95 s.
  Die Seite warnt ab ~10 Tagen und hat einen Abbrechen-Knopf.
* Details, Vor-/Nachteile und Neubau: `standalone/README.md`.

## Grenzen / bekannte Datenlücken

- **Datenlücken der Quelle:** Der Datensatz wird von einem GitHub-Action-Cronjob befüllt;
  verpasste Läufe hinterlassen stundenweise Lücken (im Datensatz-README dokumentiert:
  z. B. 2026-11 ≈ 23 h, 2026-12 ≈ 112 h). Das Tool erkennt Tage mit auffällig wenigen
  Abfahrten automatisch und zeigt eine Warnung an.
- **Monatsdateien** enthalten die angrenzenden Randtage (z. B. `data-2026-11.parquet`:
  31.10. 22:29 bis 01.12. 00:01), damit Fahrten über Mitternacht/Monatswechsel
  mit abgedeckt sind.
- **Kein Live-Betrieb:** Der Datensatz endet mit dem letzten vollständigen Monat.
  Für Live-/Tagesdaten ist die DB OpenBoards API bzw. der MQTT-Broker zuständig.
- **Nur Deutschland:** ausländische Bahnhöfe sind nicht enthalten.
- **1-Minuten-Auflösung** (die DB schneidet Sekunden ab); kleine negative Verspätungen
  (−1, −2 min) sind Rundungseffekte.
- **Gekuppelte Züge** (z. B. ICE 690 + ICE 2806) erscheinen als zwei Fahrten – das ist korrekt.
- `stations.json` wird beim ersten Start automatisch erzeugt (Name, EVA-Nummern, Haltezahl).

## Dateien

| Datei | Zweck |
|---|---|
| `core.py` | Stationssuche, Monats-Download, DuckDB-Abfrage, Statistik, Lückenwarnung |
| `mobilithek.py` | Mobilithek-Anbindung (Login, Download, Normalisierung) |
| `fgform.py` | lädt die DB-Formular-Vorlage von der offiziellen URL |
| `app.py` | FastAPI-Server, Job-Verwaltung, API-Endpunkte |
| `static/index.html` | Weboberfläche (Vanilla JS, kein Build) |
| `static/fahrgastrechte.js` | Formular ausfüllen (gemeinsam mit der Standalone-Variante) |
| `build_stations.py` | erzeugt `stations.json` (Bahnhofsindex) |
| `stations.json` | Bahnhofsindex (~5.250 Namen mit EVA-Listen), generiert |
| `cache/` | heruntergeladene Monats-Parquet-Dateien, generiert |
| `start.sh` | Startskript |
| `standalone/` | eigenständige HTML-Version (Details in `standalone/README.md`) |
