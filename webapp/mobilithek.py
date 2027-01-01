"""Mobilithek-Datenquelle (Bahn-Vorhersage „Geparste Zugverspätungen").

Ablauf
------
1. Login per OAuth2 „password grant" gegen Keycloak (Realm ``MDP``, Client ``Platform``)
   -> Bearer-Token (1 h gültig). Zugangsdaten werden **nur im Speicher** gehalten.
2. Metadaten des Angebots ``938616012299546624`` lesen -> Liste der Jahres-Archive
   (``2021.tar`` … ``2025.tar``, zusammen ~56 GB).
3. Archiv über ``/mdp-api/mdp-msa-files/v1/aux/<offerId>/<datei>`` laden
   (Header ``Authorization: Bearer`` und ``Accept: */*``).
4. Archiv entpacken und in das interne Schema normalisieren (wie der
   Hugging-Face-Datensatz), monatsweise zwischengespeichert -> der Rest des
   Programms (``core.py``) bleibt unverändert.

Wichtig
-------
* Das Angebot ist ``NON_PUBLIC`` mit ``providerApprovalRequired: true``: Downloads
  funktionieren erst, wenn der Datengeber (Bahn-Vorhersage) das Abonnement der
  Organisation freigegeben hat. Ohne Freigabe antwortet der Datei-Endpunkt mit
  HTTP 403 „Permission denied".
* Der Token wird nirgends gespeichert; jede Abfrage meldet sich neu an.
* Der Endpunkt liefert **keine** CORS-Header -> im Browser (auch standalone) nicht
  direkt nutzbar, daher läuft Mobilithek nur über den Server.
"""

from __future__ import annotations

import io
import os
import shutil
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

BASE = "https://mobilithek.info"
TOKEN_URL = BASE + "/auth/realms/MDP/protocol/openid-connect/token"
CLIENT_ID = "Platform"

OFFER_DELAYS = "938616012299546624"    # Bahn-Vorhersage: Geparste Verspätungen
OFFER_STOPS = "940263406913355776"     # Bahn-Vorhersage: Haltestellendaten (öffentlich)

# Zugarten, die in die normalisierten Monatsdateien übernommen werden
KEEP_TYPES = ("ICE", "IC", "EC", "ECE", "RJ", "RJX", "FLX", "NJ", "EN", "TGV")

MOB_DIRNAME = "mobilithek"
STOPS_NAME = "stops.parquet"
STOPS_MAP_NAME = "stops_map.parquet"


class MobilithekError(RuntimeError):
    """Fehler mit klarer, für die Oberfläche geeigneter Meldung."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def _request(url: str, *, token: str | None = None, method: str = "GET",
             data: bytes | None = None, headers: dict | None = None,
             timeout: int = 60):
    h = {"Accept": "*/*", "User-Agent": "db-delay-browser/1.0"}
    if token:
        h["Authorization"] = "Bearer " + token
    if data is not None:
        h.setdefault("Content-Type", "application/x-www-form-urlencoded")
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    return urllib.request.urlopen(req, timeout=timeout)


def login(email: str, password: str) -> str:
    """OAuth2 password grant -> Access-Token. Zugangsdaten werden nicht gespeichert."""
    if not email or not password:
        raise MobilithekError("Für Mobilithek werden E-Mail und Passwort benötigt.")
    body = urllib.parse.urlencode({
        "grant_type": "password",
        "client_id": CLIENT_ID,
        "username": email,
        "password": password,
        "scope": "openid",
    }).encode()
    try:
        with _request(TOKEN_URL, data=body, method="POST", timeout=30) as r:
            import json
            tok = json.load(r).get("access_token")
    except urllib.error.HTTPError as e:
        if e.code in (400, 401):
            raise MobilithekError(
                "Mobilithek-Login fehlgeschlagen: E-Mail oder Passwort ist falsch "
                "(oder das Konto ist gesperrt).", e.code) from None
        raise MobilithekError(f"Mobilithek-Login: HTTP {e.code}", e.code) from None
    except Exception as e:  # noqa: BLE001
        raise MobilithekError(f"Mobilithek nicht erreichbar: {type(e).__name__}: {e}") from None
    if not tok:
        raise MobilithekError("Mobilithek-Login lieferte kein Token.")
    return tok


def offer_metadata(token: str, offer_id: str = OFFER_DELAYS) -> dict:
    url = f"{BASE}/mdp-api/mdp-msa-metadata/v2/offers/{offer_id}"
    try:
        with _request(url, token=token, headers={"Accept": "application/json"}, timeout=30) as r:
            import json
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise MobilithekError(f"Mobilithek-Metadaten: HTTP {e.code}", e.code) from None
    except Exception as e:  # noqa: BLE001
        raise MobilithekError(f"Mobilithek nicht erreichbar: {type(e).__name__}: {e}") from None


@dataclass
class OfferFile:
    name: str
    size: int
    year: int


def offer_files(token: str, offer_id: str = OFFER_DELAYS) -> list[OfferFile]:
    """Jahres-Archive des Angebots (aus ``contentData``)."""
    meta = offer_metadata(token, offer_id)
    out: list[OfferFile] = []
    for f in meta.get("contentData") or []:
        name = f.get("fileName") or ""
        if not name:
            continue
        digits = "".join(ch for ch in name if ch.isdigit())
        year = int(digits) if len(digits) == 4 else 0
        out.append(OfferFile(name=name, size=int(f.get("byteSize") or 0), year=year))
    return sorted(out, key=lambda f: (f.year, f.name))


def access_info(token: str, offer_id: str = OFFER_DELAYS) -> dict:
    """``{'accessible': bool}`` – ob der Datengeber die Inhaltsdaten freigegeben hat."""
    url = f"{BASE}/mdp-api/mdp-msa-files/v1/aux/{offer_id}/content-data-accessible"
    try:
        with _request(url, token=token, headers={"Accept": "application/json"}, timeout=30) as r:
            import json
            body = r.read().decode(errors="replace").strip().lower()
            return {"accessible": body == "true", "raw": body[:40]}
    except urllib.error.HTTPError as e:
        return {"accessible": False, "raw": f"HTTP {e.code}"}
    except Exception as e:  # noqa: BLE001
        return {"accessible": False, "raw": f"{type(e).__name__}"}


def download(token: str, offer_id: str, filename: str, dest: Path,
             progress_cb=None, timeout: int = 600) -> Path:
    """Lädt eine Datei des Angebots. Klare Fehlermeldung bei fehlender Freigabe."""
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = f"{BASE}/mdp-api/mdp-msa-files/v1/aux/{offer_id}/{urllib.parse.quote(filename)}"
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with _request(url, token=token, timeout=timeout) as r:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            last = 0.0
            with open(tmp, "wb") as fh:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    now = time.time()
                    if progress_cb and (now - last > 0.3 or (total and done >= total)):
                        last = now
                        frac = (done / total) if total else 0.0
                        progress_cb(min(frac, 1.0),
                                    f"{done/1e6:.0f} / {total/1e6:.0f} MB" if total else f"{done/1e6:.0f} MB")
        tmp.replace(dest)
        return dest
    except urllib.error.HTTPError as e:
        tmp.unlink(missing_ok=True)
        if e.code == 403:
            raise MobilithekError(
                "Mobilithek verweigert den Download (403 Permission denied). Das Angebot ist nur "
                "mit einem freigegebenen Abonnement nutzbar: Als Bestellmanager einer Organisation "
                "auf der Angebotsseite „Abonnieren“ beantragen und auf die Freigabe durch "
                "Bahn-Vorhersage warten.", 403) from None
        if e.code == 401:
            raise MobilithekError("Mobilithek: Anmeldung abgelaufen – bitte erneut abfragen.", 401) from None
        raise MobilithekError(f"Mobilithek-Download fehlgeschlagen: HTTP {e.code}", e.code) from None
    except Exception as e:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        raise MobilithekError(f"Mobilithek-Download fehlgeschlagen: {type(e).__name__}: {e}") from None


# ---------------------------------------------------------------------------
# Haltestellen-Zuordnung (öffentliches Angebot, frei zugänglich)
# ---------------------------------------------------------------------------

def ensure_stops(token: str, mob_dir: Path) -> Path:
    """Lädt die öffentlichen Haltestellendaten und baut stop_id -> (eva, Name)."""
    mob_dir.mkdir(parents=True, exist_ok=True)
    stops_path = mob_dir / STOPS_NAME
    map_path = mob_dir / STOPS_MAP_NAME
    if map_path.exists() and map_path.stat().st_size > 0:
        return map_path

    download(token, OFFER_STOPS, "stops.parquet", stops_path)

    import duckdb
    con = duckdb.connect()
    try:
        # stop_id -> EVA (parent_station bei Bahnsteig-Haltestellen, sonst stop_id selbst)
        con.execute(f"""
            COPY (
                SELECT stop_id, stop_name,
                       lpad(CAST(COALESCE(parent_station, stop_id) AS VARCHAR), 8, '0') AS eva
                FROM read_parquet('{stops_path}')
            ) TO '{map_path}' (FORMAT PARQUET)
        """)
    finally:
        con.close()
    return map_path


# ---------------------------------------------------------------------------
# Normalisierung: Bahn-Vorhersage-Schema -> internes Schema
# ---------------------------------------------------------------------------

NORMALIZE_SQL = """
INSERT INTO norm
WITH f AS (
    SELECT *
    FROM read_parquet(?)
    WHERE is_final = true
      AND category IN (SELECT unnest(?))
),
g AS (
    SELECT
        trip_id,
        stop_sequence,
        any_value(stop_id)                                  AS stop_id,
        any_value(category)                                 AS category,
        any_value(number)                                   AS number,
        any_value(line)                                     AS line,
        any_value(trip_headsign)                            AS trip_headsign,
        max(CASE WHEN is_arrival THEN time_schedule END)    AS arr_sched,
        max(CASE WHEN is_arrival THEN time_real END)        AS arr_real,
        max(CASE WHEN is_arrival THEN delay END)            AS arr_delay_s,
        max(CASE WHEN NOT is_arrival THEN time_schedule END) AS dep_sched,
        max(CASE WHEN NOT is_arrival THEN time_real END)     AS dep_real,
        max(CASE WHEN NOT is_arrival THEN delay END)         AS dep_delay_s,
        bool_or(CASE WHEN is_arrival THEN is_cancelled ELSE false END)     AS arr_canc,
        bool_or(CASE WHEN NOT is_arrival THEN is_cancelled ELSE false END) AS dep_canc
    FROM f
    GROUP BY trip_id, stop_sequence
)
SELECT
    s.eva                                          AS eva,
    s.stop_name                                    AS station_name,
    g.category                                     AS train_type,
    CAST(g.number AS VARCHAR)                      AS train_number,
    CAST(g.line AS VARCHAR)                        AS line_number,
    h.stop_name                                    AS final_destination_station,
    g.arr_sched                                    AS arrival_planned_time,
    COALESCE(g.arr_real, g.arr_sched)              AS arrival_change_time,
    g.dep_sched                                    AS departure_planned_time,
    COALESCE(g.dep_real, g.dep_sched)              AS departure_change_time,
    COALESCE(g.arr_canc, false)                    AS arrival_is_canceled,
    COALESCE(g.dep_canc, false)                    AS departure_is_canceled,
    CAST(g.dep_delay_s AS INTEGER)                 AS delay_seconds,
    false                                          AS is_additional_stop,
    false                                          AS is_replacement_train,
    CAST(NULL AS VARCHAR)                          AS replaced_train_type,
    CAST(NULL AS VARCHAR)                          AS replaced_train_number,
    true                                           AS has_plan_record,
    CAST(g.trip_id AS VARCHAR)                     AS train_line_ride_id,
    CAST(g.stop_sequence AS INTEGER)               AS train_line_station_num,
    CAST(g.trip_id AS VARCHAR) || '-' || CAST(g.stop_sequence AS VARCHAR) AS id
FROM g
LEFT JOIN stops_map s ON g.stop_id = s.stop_id
LEFT JOIN stops_map h ON g.trip_headsign = h.stop_id
WHERE s.eva IS NOT NULL
"""

NORMALIZE_SCHEMA = """
CREATE TABLE IF NOT EXISTS norm (
    eva VARCHAR,
    station_name VARCHAR,
    train_type VARCHAR,
    train_number VARCHAR,
    line_number VARCHAR,
    final_destination_station VARCHAR,
    arrival_planned_time TIMESTAMP,
    arrival_change_time TIMESTAMP,
    departure_planned_time TIMESTAMP,
    departure_change_time TIMESTAMP,
    arrival_is_canceled BOOLEAN,
    departure_is_canceled BOOLEAN,
    delay_seconds INTEGER,
    is_additional_stop BOOLEAN,
    is_replacement_train BOOLEAN,
    replaced_train_type VARCHAR,
    replaced_train_number VARCHAR,
    has_plan_record BOOLEAN,
    train_line_ride_id VARCHAR,
    train_line_station_num INTEGER,
    id VARCHAR
)
"""


def normalize_day(con, day_file: Path, stops_map: Path, types=KEEP_TYPES) -> int:
    """Normalisiert eine Tagesdatei in die Tabelle ``norm``."""
    # DuckDB erlaubt keine Prepared-Parameter in CREATE VIEW – Dateipfade daher
    # als (escapte) Literale einsetzen.
    con.execute(f"CREATE OR REPLACE TEMP VIEW stops_map AS SELECT * FROM read_parquet('{_lit(stops_map)}')")
    con.execute(NORMALIZE_SQL, [str(day_file), list(types)])
    return con.execute("SELECT count(*) FROM norm").fetchone()[0]


def _lit(p: Path) -> str:
    return str(p).replace("'", "''")


def write_month(con, month: str, out_dir: Path):
    """Schreibt die Zeilen eines Monats im Hugging-Face-Schema."""
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"mob-{month}.parquet"
    tmp = target.with_suffix(".parquet.part")
    # Internes Schema: eine Zeile pro Halt, delay_in_min in Minuten
    con.execute(f"""
        COPY (
            SELECT
                eva, station_name, train_type, train_number, line_number,
                final_destination_station,
                CAST(ROUND(delay_seconds / 60.0) AS INTEGER) AS delay_in_min,
                COALESCE(arrival_change_time, departure_change_time) AS time,
                arrival_is_canceled, departure_is_canceled,
                is_additional_stop, is_replacement_train,
                replaced_train_type, replaced_train_number, has_plan_record,
                train_line_ride_id, train_line_station_num,
                arrival_planned_time, arrival_change_time,
                departure_planned_time, departure_change_time,
                id
            FROM norm
            WHERE CAST(COALESCE(departure_planned_time, arrival_planned_time) AS DATE)
                  BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
        ) TO '{tmp}' (FORMAT PARQUET, COMPRESSION ZSTD)
    """, [month_start(month), month_end(month)])
    tmp.replace(target)
    return target


def month_start(month: str) -> str:
    return f"{month}-01"


def month_end(month: str) -> str:
    y, m = int(month[:4]), int(month[5:7])
    if m == 12:
        return f"{y + 1:04d}-01-01"
    return f"{y:04d}-{m + 1:02d}-01"


def normalize_tar(tar_path: Path, stops_map: Path, out_dir: Path,
                  wanted_months: list[str], progress_cb=None) -> list[Path]:
    """Entpackt ein Jahres-Archiv (streamend) und schreibt die gewünschten Monate."""
    import duckdb

    con = duckdb.connect()
    con.execute("SET memory_limit='1200MB'")
    con.execute("SET threads=2")
    con.execute(NORMALIZE_SCHEMA)

    started = time.time()
    n_files = 0
    total_members = None
    tmpdir = Path(tempfile.mkdtemp(prefix="mobtar_"))
    try:
        with tarfile.open(tar_path, "r|") as tf:
            for member in tf:
                if not member.isfile() or not member.name.lower().endswith(".parquet"):
                    continue
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                day = tmpdir / "day.parquet"
                with open(day, "wb") as out:
                    shutil.copyfileobj(fh, out, length=1 << 20)
                try:
                    normalize_day(con, day, stops_map)
                except Exception as exc:  # noqa: BLE001 – eine kaputte Tagesdatei soll den Lauf nicht abbrechen
                    if progress_cb:
                        progress_cb(0.05, f"Tagesdatei {member.name} übersprungen: {exc}")
                day.unlink(missing_ok=True)
                n_files += 1
                if progress_cb and n_files % 5 == 0:
                    span = max(1.0, time.time() - started)
                    progress_cb(0.05, f"{n_files} Tagesdateien verarbeitet ({n_files/span:.1f}/s)")

        written: list[Path] = []
        for i, month in enumerate(wanted_months):
            cnt = con.execute(
                "SELECT count(*) FROM norm WHERE CAST(COALESCE(departure_planned_time, arrival_planned_time) AS DATE) "
                "BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)", [month_start(month), month_end(month)]
            ).fetchone()[0]
            if cnt == 0:
                continue
            if progress_cb:
                progress_cb(0.05 + 0.04 * (i + 1), f"Schreibe Monat {month} ({cnt:,} Halte) …".replace(",", "."))
            written.append(write_month(con, month, out_dir))
        return written
    finally:
        con.close()
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Cache-Verwaltung
# ---------------------------------------------------------------------------

def mob_dir(cache_dir: Path) -> Path:
    return Path(cache_dir) / MOB_DIRNAME


def normalized_months(cache_dir: Path) -> list[str]:
    d = mob_dir(cache_dir)
    if not d.exists():
        return []
    return sorted(p.name[len("mob-"):-len(".parquet")] for p in d.glob("mob-*.parquet"))


def month_file(cache_dir: Path, month: str) -> Path:
    return mob_dir(cache_dir) / f"mob-{month}.parquet"


def tar_file(cache_dir: Path, year: int) -> Path:
    return mob_dir(cache_dir) / f"{year}.tar"


def ensure_month(token: str, cache_dir: Path, month: str, progress_cb=None) -> Path:
    """Stellt sicher, dass der Monat als normalisierte Parquet vorliegt."""
    cache_dir = Path(cache_dir)
    target = month_file(cache_dir, month)
    if target.exists() and target.stat().st_size > 0:
        return target

    year = int(month[:4])
    files = offer_files(token)
    wanted = [f for f in files if f.year == year]
    if not wanted:
        have = ", ".join(str(f.year) for f in files) or "keine"
        raise MobilithekError(
            f"Für {year} liegt im Mobilithek-Angebot kein Archiv vor (verfügbar: {have}).")

    tar = tar_file(cache_dir, year)

    def dl_progress(frac, note):
        if progress_cb:
            progress_cb(0.02 + 0.35 * frac, f"Lade {year}.tar von Mobilithek … ({note})")

    if not tar.exists() or tar.stat().st_size == 0:
        download(token, OFFER_DELAYS, wanted[0].name, tar, progress_cb=dl_progress)

    if progress_cb:
        progress_cb(0.40, f"Entpacke {year}.tar …")
    stops_map = ensure_stops(token, mob_dir(cache_dir))

    def norm_progress(frac, note):
        if progress_cb:
            progress_cb(0.40 + 0.55 * frac, note)

    normalize_tar(tar, stops_map, mob_dir(cache_dir), [month], progress_cb=norm_progress)

    if not target.exists():
        raise MobilithekError(
            f"Im Archiv {year}.tar sind keine Daten für {month} enthalten "
            f"(das Archiv enthält nur die Monate, die bis zur Erstellung vorlagen).")
    return target
