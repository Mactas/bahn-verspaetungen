# Datenquellen: Recherche, Schema, Grenzen

Zusammenfassung der Quellen-Recherche, die dem Tool zugrunde liegt. Ergebnis: Es gibt
keinen öffentlichen Endpunkt „Verspätung von Zug X an Tag Y" – historische Verspätungen
kommen aus zwei Datensätzen, die beide aus der DB-Infrastruktur stammen.

| Quelle | Zeitraum | Auflösung | Verspätung | Zugang | Lizenz |
|---|---|---|---|---|---|
| **Hugging Face** `piebro/deutsche-bahn-data` | 2024-07 … 2026-11, monatlich | ein Halt (Ankunft + Abfahrt) | `delay_in_min` | frei (CORS + Range) | CC BY 4.0 |
| **Mobilithek** Offer `938616012299546624` | 2021-09 … 2025, Jahres-`.tar` | ein Haltereignis (`is_arrival`) | `delay` in s | Login + Freigabe | ODbL |
| DB OpenBoards API | jetzt + 30 Tage | Tafel je Bahnhof, max. 8 h | kein Feld (`time` − `timeSchedule`) | DB-API-Keys | Web-Bahnhofstafel |

## 1. Hugging Face (Standardquelle)

`https://huggingface.co/datasets/piebro/deutsche-bahn-data` →
`monthly_processed_data/data-YYYY-MM.parquet` (29 Dateien, 2024-07 bis 2026-11,
60–380 MB je Monat, ~14 Mio. Zeilen/Monat).

**Schema** (23 Spalten): `station_name`, `xml_station_name`, `eva`, `train_number`,
`line_number`, `final_destination_station`, `delay_in_min`, `time`,
`arrival_is_canceled`, `departure_is_canceled`, `train_type`, `is_additional_stop`,
`is_replacement_train`, `replaced_train_type`, `replaced_train_number`,
`has_plan_record`, `train_line_ride_id`, `train_line_station_num`,
`arrival_planned_time`, `arrival_change_time`, `departure_planned_time`,
`departure_change_time`, `id`.

**Wie die Strecke gebildet wird**

1. Bahnhofsname → **alle** EVA-Nummern (z. B. Berlin Hauptbahnhof: 3 EVAs)
2. Abfahrten am Start (`departure_planned_time` im Zeitraum) und Ankünfte am Ziel
   werden über den Fahrtenschlüssel verbunden: `ride_key` = `id` ohne die letzte
   Haltenummer (`-3994803738459763974-2611020649-3` → `-3994803738459763974-2611020649`)
3. Das Ziel muss **nach** dem Start liegen (`train_line_station_num` Start < Ziel) –
   so zählen nur Fahrten in der richtigen Richtung
4. Verspätung = `*_change_time − *_planned_time` in Minuten (negativ = verfrüht)

**Fallstricke**

- Zeitstempel sind **deutsche Ortszeit** (Europe/Berlin), keine UTC-Umrechnung
- Monatsdateien enthalten die angrenzenden Randtage (z. B. `data-2026-11.parquet`:
  31.10. 22:29 bis 01.12. 00:01) → Fahrten über Mitternacht/Monatswechsel sind abgedeckt
- Eine Fahrt kann in **zwei** Monatsdateien auftauchen (Abfahrt in der einen, Ankunft in
  der nächsten) → über alle Dateien hinweg paaren und deduplizieren
- Auflösung 1 Minute (die DB schneidet Sekunden ab), kleine negative Verspätungen
  (−1, −2 min) sind Rundungseffekte
- **Datenlücken:** Der Datensatz wird stündlich von einem GitHub-Action-Cronjob befüllt;
  verpasste Läufe hinterlassen Lücken (README des Datensatzes: 2026-11 ≈ 23 h,
  2026-12 ≈ 112 h). Das Tool erkennt Tage mit auffällig wenigen Abfahrten und warnt
- Gekuppelte Züge (ICE 690 + ICE 2806) erscheinen als zwei Fahrten – korrekt
- Nur Deutschland, kein Live-Betrieb

## 2. Mobilithek (Bahn-Vorhersage)

Angebot **`938616012299546624`** „Geparste deutschlandweite Verspätungsdaten",
Jahres-Archive `2021.tar` … `2025.tar` (zusammen ~56 GB).

**Schema** (ein Haltereignis pro Zeile): `trip_id`, `time_schedule`, `time_real`,
`update_timestamp`, `delay` (Sekunden), `dwell_time_schedule`, `dwell_time_real`,
`is_final`, `is_arrival`, `is_cancelled`, `is_regional`, `category`, `number`, `line`,
`operator`, `stop_id`, `platform_id_schedule`, `platform_id_real`, `lat`, `lon`,
`distance_traveled`, `initial_scheduled_departure`, `initial_stop_id`, `stop_sequence`,
`trip_headsign`, `is_betriebshalt`, `pickup_drop_off_type`, `message_codes`.

**Zugriff** (im Code: `webapp/mobilithek.py`):

- Login: OAuth2-Password-Grant gegen Keycloak, Realm `MDP`, Client `Platform` →
  Bearer-Token, 1 h gültig
- Datei-Download: `/mdp-api/mdp-msa-files/v1/aux/<offerId>/<datei>` mit
  `Authorization: Bearer …` **und** `Accept: */*` (ohne Accept kommt 406)
- `stop_id` → EVA über das **öffentliche** Angebot `940263406913355776`
  (`stops.parquet`; `parent_station` ist die EVA bei Bahnsteig-Haltestellen)

**Fallstricke**

- `is_final = true` filtern – ab 09/2023 enthält der Datensatz alle Prognosestände
- `is_arrival` beachten: jeder Halt erzeugt meist zwei Zeilen (Ankunft + Abfahrt);
  Ankunft und Abfahrt haben **dieselbe** `stop_sequence` (bestätigt im Parser-Code von
  Bahn-Vorhersage)
- `time_real` heißt irreführend – es ist die *prognostizierte* Zeit; tatsächlich nur bei
  `is_final`
- **Freigabe nötig:** Das Angebot ist `NON_PUBLIC` mit `providerApprovalRequired: true`.
  Ohne freigegebenes Abonnement antwortet der Datei-Endpunkt mit
  `403 Permission denied file …`. Abhilfe: als Bestellmanager einer Organisation auf der
  Angebotsseite „Abonnieren" beantragen und die Freigabe durch Bahn-Vorhersage abwarten
- **Kein CORS:** Die Mobilithek-API sendet keine CORS-Header → im Browser (`file://`)
  nicht direkt nutzbar; die Standalone-HTML nutzt dafür den Server
- **Kein Range:** Dateien werden immer komplett übertragen (kein `Content-Range`)
- Jahresarchive sind groß → Download + Normalisierung dauern einige Minuten

## 3. DB OpenBoards API (nicht verwendet)

`https://apis.deutschebahn.com/db-api-marketplace/apis/open-boards/v1` mit
`POST /departures` und `POST /arrivals`; Header `DB-Client-ID` / `DB-Api-Key`.
Sie liefert **kein** Verspätungsfeld (Verspätung = `time` − `timeSchedule`), deckt nur
max. 30 Tage zurück ab und maximal 8 h pro Request – für dieses Tool ungeeignet.
Verifiziert: 401 ohne Keys, 405 für andere Methoden, kein CORS-Preflight.

## 4. Maßzahlen der Browser-Variante

Gemessen gegen `data-2026-11.parquet` (118 Row-Groups, 14,4 Mio. Zeilen):

| Zeitraum | Row-Groups | geladen | Dauer |
|---|---|---|---|
| 1 Tag | 8 | ≈15 MB | ≈8 s |
| 3 Tage | 16 | ≈38 MB | ≈24 s |
| 7 Tage | 28 | ≈58 MB | ≈36 s |
| 4 Wochen | 118 (alle) | ≈221 MB | ≈95 s |

Der Browser liest nur die Row-Groups, deren Zeitstatistiken (`min_value`/`max_value` je
Spalte) das Fenster überlappen, und davon nur 17 der 23 Spalten.
