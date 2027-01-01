"""Kernlogik für das Verspätungs-Browsertool.

Datenquelle
-----------
Hugging-Face-Datensatz ``piebro/deutsche-bahn-data`` (CC BY 4.0, Quelle: DB Timetables API),
Verzeichnis ``monthly_processed_data/data-YYYY-MM.parquet`` – eine Datei pro Kalendermonat,
Zeitstempel in deutscher Ortszeit (Europe/Berlin, naive Timestamps, keine UTC).

Das Schema weicht vom Bahn-Vorhersage-Parquet ab (siehe docs/quellen.md):
``delay_in_min``, ``departure_planned_time`` / ``departure_change_time``,
``arrival_planned_time`` / ``arrival_change_time``, ``train_type``, ``train_number``,
``station_name``, ``eva``, ``train_line_station_num`` …

Eine Zugfahrt über mehrere Stationen wird über ``ride_key`` verbunden – das ist die
Spaltenspalte ``id`` ohne die anhängende Haltenummer:
``-3994803738459763974-2611020649-3``  →  ``-3994803738459763974-2611020649``.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import duckdb
import requests

import mobilithek

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = Path(os.environ.get("DBDELAY_CACHE", BASE_DIR / "cache"))
STATIONS_FILE = BASE_DIR / "stations.json"

HF_OWNER = "piebro"
HF_DATASET = "deutsche-bahn-data"
HF_SUBDIR = "monthly_processed_data"
HF_TREE_URL = f"https://huggingface.co/api/datasets/{HF_OWNER}/{HF_DATASET}/tree/main/{HF_SUBDIR}"
HF_FILE_URL = (
    "https://huggingface.co/datasets/{o}/{d}/resolve/main/{s}/data-{m}.parquet"
)

# Zugarten, die in der Datenbank vorkommen und für Fernverkehr relevant sind
ALLOWED_TYPES = ["ICE", "IC", "EC", "ECE", "RJ", "RJX", "FLX", "NJ", "EN", "TGV"]

AVAILABLE_MONTHS_TTL = 600  # Sekunden
_available_months_cache: tuple[float, list[str]] | None = None
_cache_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Dateien / Monate
# ---------------------------------------------------------------------------

def month_file(month: str) -> Path:
    return CACHE_DIR / f"data-{month}.parquet"


def available_months(force: bool = False) -> list[str]:
    """Welche Monatsdateien liegen auf Hugging Face? (Liste 'YYYY-MM' aufsteigend)."""
    global _available_months_cache
    now = time.time()
    if not force and _available_months_cache and now - _available_months_cache[0] < AVAILABLE_MONTHS_TTL:
        return _available_months_cache[1]
    try:
        r = requests.get(HF_TREE_URL, timeout=30)
        r.raise_for_status()
        months = []
        for e in r.json():
            m = re.search(r"data-(\d{4}-\d{2})\.parquet$", e.get("path", ""))
            if m:
                months.append(m.group(1))
        months = sorted(set(months))
    except Exception:  # noqa: BLE001 – offline: nur lokal vorhandene Monate
        months = []
    # Offline-Fallback: bereits heruntergeladene Monate bleiben nutzbar
    months = sorted(set(months) | set(cached_months()))
    _available_months_cache = (now, months)
    return months


def months_between(start: date, end: date) -> list[str]:
    out = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def cached_months() -> list[str]:
    if not CACHE_DIR.exists():
        return []
    return sorted(
        p.stem.replace("data-", "")
        for p in CACHE_DIR.glob("data-*.parquet")
        if p.stat().st_size > 0
    )


# ---------------------------------------------------------------------------
# Datenquelle 2: Mobilithek (Bahn-Vorhersage, seit 09/2021)
# ---------------------------------------------------------------------------

_mob_months_cache: tuple[float, list[str]] | None = None
MOB_MONTHS_TTL = 600


def _mob_token(user: str | None, password: str | None) -> str:
    """Login nur im Speicher – Zugangsdaten werden nie persistiert."""
    return mobilithek.login(user or "", password or "")


def available_months_mobilithek(user: str | None, password: str | None,
                               tok: str | None = None) -> list[str]:
    """Monate, die im Mobilithek-Angebot als Jahresarchive verfügbar sind.

    Das Angebot liefert Jahres-TARs (2021 … 2025); daraus werden die Monate
    abgeleitet. Zusätzlich zählen bereits normalisierte Monate im Cache.
    """
    global _mob_months_cache
    now = time.time()
    if tok is None and _mob_months_cache and now - _mob_months_cache[0] < MOB_MONTHS_TTL:
        return _mob_months_cache[1]
    token = tok or _mob_token(user, password)
    files = mobilithek.offer_files(token)
    months: list[str] = []
    for f in files:
        if not f.year:
            continue
        # Jahresarchiv -> alle Monate des Jahres (2026 ist noch nicht archiviert)
        for m in range(1, 13):
            months.append(f"{f.year:04d}-{m:02d}")
    months = sorted(set(months) | set(mobilithek.normalized_months(CACHE_DIR)))
    _mob_months_cache = (now, months)
    return months


def _mobilithek_month(p: "QueryParams", month: str, progress_cb=None) -> Path:
    token = _mob_token(p.mob_user, p.mob_password)
    try:
        return mobilithek.ensure_month(token, CACHE_DIR, month, progress_cb=progress_cb)
    except mobilithek.MobilithekError as exc:
        raise MobilithekAccessError(str(exc), exc.code) from None


class MobilithekAccessError(RuntimeError):
    """Mobilithek-Zugriff nicht möglich (Login, Freigabe, Download)."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


def ensure_month(month: str, progress_cb=None) -> Path:
    """Lädt eine Monatsdatei herunter, falls nicht schon im Cache."""
    dst = month_file(month)
    if dst.exists() and dst.stat().st_size > 0:
        if progress_cb:
            progress_cb(month, 1.0, "aus dem Cache")
        return dst

    url = HF_FILE_URL.format(o=HF_OWNER, d=HF_DATASET, s=HF_SUBDIR, m=month)
    tmp = dst.with_suffix(".parquet.part")
    with _cache_lock:
        if dst.exists() and dst.stat().st_size > 0:
            return dst
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with requests.get(url, stream=True, timeout=(30, 300)) as r:
            if r.status_code == 404:
                raise FileNotFoundError(f"Monat {month} ist im Datensatz nicht vorhanden.")
            r.raise_for_status()
            total = int(r.headers.get("content-length") or 0)
            done = 0
            last = 0.0
            with open(tmp, "wb") as fh:
                for chunk in r.iter_content(chunk_size=1 << 20):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    done += len(chunk)
                    now = time.time()
                    if progress_cb and (now - last > 0.2 or (total and done >= total)):
                        last = now
                        frac = (done / total) if total else 0.0
                        progress_cb(month, min(frac, 1.0), f"{done/1e6:.0f} / {total/1e6:.0f} MB" if total else f"{done/1e6:.0f} MB")
        tmp.replace(dst)
    if progress_cb:
        progress_cb(month, 1.0, "geladen")
    return dst


# ---------------------------------------------------------------------------
# Bahnhöfe
# ---------------------------------------------------------------------------

_stations: list[dict] | None = None


def stations() -> list[dict]:
    """Bahnhofsindex (Name + EVA-Nummern). Wird bei Bedarf automatisch erzeugt."""
    global _stations
    if _stations is None:
        if not STATIONS_FILE.exists() or STATIONS_FILE.stat().st_size == 0:
            _write_stations_index()
        _stations = json.loads(STATIONS_FILE.read_text(encoding="utf-8"))
    return _stations


def _write_stations_index() -> None:
    """Erzeugt stations.json aus den neuesten Monatsdateien (einmalig, ~15 s)."""
    months = available_months()[-2:]
    if not months:
        raise FileNotFoundError(
            "stations.json fehlt und es sind keine Monatsdateien verfügbar. "
            "Bitte einmalig `python3 webapp/build_stations.py 2026-10 2026-11` ausführen "
            "(oder Internetverbindung prüfen).")
    merged: dict[tuple[str, str], dict] = {}
    con = duckdb.connect()
    try:
        for m in months:
            path = ensure_month(m)
            rows = con.execute(
                "SELECT eva, station_name, count(*) AS stops, "
                "       sum(CASE WHEN train_type IN ('ICE','IC','EC','ECE') THEN 1 ELSE 0 END) AS ld "
                "FROM read_parquet(?) WHERE station_name IS NOT NULL GROUP BY 1, 2",
                [str(path)],
            ).fetchall()
            for eva, name, stops, ld in rows:
                d = merged.setdefault((eva, name), {"e": eva, "n": name, "s": 0, "l": 0})
                d["s"] += int(stops)
                d["l"] += int(ld or 0)
    finally:
        con.close()
    by_name: dict[str, dict] = {}
    for d in merged.values():
        g = by_name.setdefault(d["n"], {"n": d["n"], "e": [], "l": 0, "s": 0})
        g["e"].append(d["e"])
        g["l"] += d["l"]
        g["s"] += d["s"]
    out = sorted(by_name.values(), key=lambda x: (-x["l"], x["n"]))
    for o in out:
        o["e"] = sorted(set(o["e"]))
    STATIONS_FILE.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")


def find_stations(query: str, limit: int = 20) -> list[dict]:
    """Suche nach Bahnhofsnamen (diakritik-unabhängig, inkl. "Koeln" -> "Köln")."""
    def norm(s: str) -> str:
        s = s.strip().lower()
        for a, b in (("ä", "a"), ("ö", "o"), ("ü", "u"), ("ß", "ss")):
            s = s.replace(a, b)
        for a, b in (("ae", "a"), ("oe", "o"), ("ue", "u")):
            s = s.replace(a, b)
        s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
        return s

    q = norm(query)
    if not q:
        return stations()[:limit]
    starts, contains = [], []
    for s in stations():
        n = norm(s["n"])
        flat = norm(re.sub(r"\(.*?\)", " ", s["n"]))   # "Frankfurt (Main) Süd" -> "frankfurt sued"
        flat = re.sub(r"\s+", " ", flat).strip()
        if n.startswith(q) or flat.startswith(q):
            starts.append(s)
        elif q in n or q in flat:
            contains.append(s)
        if len(starts) >= limit and len(contains) >= limit:
            break
    return (starts + contains)[:limit]


def station_by_name(name: str) -> dict | None:
    for s in stations():
        if s["n"] == name:
            return s
    return None


# ---------------------------------------------------------------------------
# Abfrage
# ---------------------------------------------------------------------------

SQL_TEMPLATE = """
SELECT
    eva,
    station_name,
    train_type,
    train_number,
    line_number,
    final_destination_station,
    train_line_station_num,
    train_line_ride_id,
    arrival_planned_time,
    arrival_change_time,
    departure_planned_time,
    departure_change_time,
    arrival_is_canceled,
    departure_is_canceled,
    is_additional_stop,
    is_replacement_train,
    replaced_train_type,
    replaced_train_number,
    has_plan_record,
    regexp_replace(id, '-[0-9]+$', '') AS ride_key
FROM read_parquet(?)
WHERE eva IN (SELECT unnest(?))
  AND train_type IN (SELECT unnest(?))
  AND (
        (eva IN (SELECT unnest(?)) AND departure_planned_time IS NOT NULL
         AND departure_planned_time >= CAST(? AS TIMESTAMP)
         AND departure_planned_time <  CAST(? AS TIMESTAMP))
     OR (eva IN (SELECT unnest(?)) AND arrival_planned_time IS NOT NULL)
      )
"""


_RAW_TIME_KEYS = (
    "departure_planned_time", "departure_change_time",
    "arrival_planned_time", "arrival_change_time",
)


def _pair_rows(rows: list[tuple], cols: list[str], measure: str,
               from_evas: list[str], to_evas: list[str]) -> list[dict]:
    """Paart Abfahrts- und Ankunftsereignisse über die Fahrt (ride_key).

    Wichtig: Das muss **über alle Monatsdateien hinweg** passieren, weil eine Fahrt
    (z. B. ICE 1272, Abfahrt 31.10. 23:35, Ankunft 01.11. 06:19) mit Abfahrt in der
    einen und Ankunft in der nächsten Monatsdatei stehen kann.
    """
    from_set, to_set = set(from_evas), set(to_evas)
    dep: dict[tuple, dict] = {}     # (ride_key, dep_planned) -> Ereignis
    arr: dict[tuple, dict] = {}     # (ride_key, arr_planned) -> Ereignis

    def rank(r: dict) -> tuple:
        return (bool(r["has_plan_record"]), -(r["train_line_station_num"] or 0))

    for row in rows:
        r = dict(zip(cols, row))
        eva = r["eva"]
        if eva in from_set and r["departure_planned_time"] is not None:
            key = (r["ride_key"], r["departure_planned_time"])
            prev = dep.get(key)
            if prev is None or rank(r) > rank(prev):
                dep[key] = r
        if eva in to_set and r["arrival_planned_time"] is not None:
            key = (r["ride_key"], r["arrival_planned_time"])
            prev = arr.get(key)
            if prev is None or rank(r) > rank(prev):
                arr[key] = r

    by_ride: dict[str, dict[str, list[dict]]] = {}
    for r in dep.values():
        by_ride.setdefault(r["ride_key"], {"dep": [], "arr": []})["dep"].append(r)
    for r in arr.values():
        by_ride.setdefault(r["ride_key"], {"dep": [], "arr": []})["arr"].append(r)

    trains = []
    for g in by_ride.values():
        for d in g["dep"]:
            for a in g["arr"]:
                if (d["train_line_station_num"] or 0) >= (a["train_line_station_num"] or 0):
                    continue
                rec = {k: v for k, v in d.items() if k not in _RAW_TIME_KEYS}
                rec.update({
                    "from_station": d["station_name"],
                    "to_station": a["station_name"],
                    "dep_planned": d["departure_planned_time"],
                    "dep_actual": d["departure_change_time"],
                    "arr_planned": a["arrival_planned_time"],
                    "arr_actual": a["arrival_change_time"],
                    "dep_canceled": d["departure_is_canceled"],
                    "arr_canceled": a["arrival_is_canceled"],
                    "dep_additional": d["is_additional_stop"],
                    "arr_additional": a["is_additional_stop"],
                    "stop_from": d["train_line_station_num"],
                    "stop_to": a["train_line_station_num"],
                })
                trains.append(_enrich(rec, measure))
    return trains


@dataclass
class QueryParams:
    from_name: str
    to_name: str
    start: date
    end: date
    types: list[str]
    min_delay: int = 1
    include_cancelled: bool = False
    measure: str = "max"  # arrival | departure | max
    source: str = "huggingface"          # huggingface | mobilithek
    mob_user: str | None = None          # nur für Mobilithek, nie gespeichert
    mob_password: str | None = None

    def __repr__(self) -> str:  # Passwort nie in Logs/Fehlermeldungen
        return (f"QueryParams(from_name={self.from_name!r}, to_name={self.to_name!r}, "
                f"start={self.start}, end={self.end}, source={self.source!r})")


def _run_month(path: Path, p: QueryParams, from_evas: list[str], to_evas: list[str], types: list[str]):
    con = duckdb.connect(config={"memory_limit": "1200MB", "threads": 2})
    try:
        # Abfahrten ab Tagesbeginn des Startdatums bis Tagesbeginn nach dem Enddatum (exklusiv);
        # Ankünfte am Ziel werden ungefiltert gelesen, weil die Abfahrt in einer anderen
        # Monatsdatei liegen kann als die Ankunft.
        ts_start = f"{p.start.isoformat()} 00:00:00"
        ts_end = f"{(p.end + timedelta(days=1)).isoformat()} 00:00:00"
        rows = con.execute(
            SQL_TEMPLATE,
            [
                str(path),
                sorted(set(from_evas) | set(to_evas)),  # src: beide Bahnhöfe
                types,
                from_evas,
                ts_start,
                ts_end,
                to_evas,
            ],
        ).fetchall()
        cols = [d[0] for d in con.description]
    finally:
        con.close()
    return cols, rows


def query(p: QueryParams, progress_cb=None) -> dict:
    """Führt die Abfrage aus. Liefert Treffer, Statistik und Metadaten."""
    warnings: list[str] = []
    from_st = station_by_name(p.from_name)
    to_st = station_by_name(p.to_name)
    if not from_st or not to_st:
        raise ValueError("Start- oder Zielbahnhof unbekannt.")

    types = [t for t in p.types if t in ALLOWED_TYPES]
    if not types:
        raise ValueError("Keine gültige Zugart gewählt.")

    wanted = months_between(p.start, p.end)
    if p.source == "mobilithek":
        have = set(available_months_mobilithek(p.mob_user, p.mob_password))
    else:
        have = set(available_months())
    months = [m for m in wanted if m in have]
    missing = [m for m in wanted if m not in have]
    if missing:
        warnings.append(
            "Für folgende Monate liegen (noch) keine Daten vor: " + ", ".join(missing)
        )
    # Hinweis: Die Monatsdateien enthalten zusätzlich die angrenzenden Randtage
    # (z. B. data-2026-11.parquet: 31.10. 22:29 bis 01.12. 00:01), sodass Fahrten über
    # Mitternacht / Monatswechsel ohne Zusatzdatei abgedeckt sind.
    if not months:
        return {
            "trains": [],
            "stats": _stats([], [], p),
            "warnings": warnings + ["Kein Datenmonat im gewählten Zeitraum verfügbar."],
            "range": {"start": p.start.isoformat(), "end": p.end.isoformat()},
            "used_months": [],
            "params": _params(from_st, to_st, types, p),
        }

    all_rows: list[tuple] = []
    cols: list[str] = []
    for i, m in enumerate(months):
        if progress_cb:
            progress_cb(0.02 + 0.85 * i / len(months), f"Lade Monatsdatei {m} …")
        if p.source == "mobilithek":
            path = _mobilithek_month(p, m, progress_cb=lambda frac, note: progress_cb(
                0.02 + 0.85 * (i + frac) / len(months), note
            ) if progress_cb else None)
        else:
            path = ensure_month(m, progress_cb=lambda mm, frac, note: progress_cb(
                0.02 + 0.85 * (i + frac) / len(months), f"Lade {mm}: {note}"
            ) if progress_cb else None)
        if progress_cb:
            progress_cb(0.02 + 0.85 * (i + 0.95) / len(months), f"Abfrage {m} …")
        c, r = _run_month(path, p, from_st["e"], to_st["e"], types)
        cols = c
        all_rows.extend(r)

    # Paaren über ALLE Monatsdateien hinweg (Fahrten können über den Monatswechsel laufen)
    trains = _pair_rows(all_rows, cols, p.measure, from_st["e"], to_st["e"])

    # Zeitraumfilter (Abfahrt am Startbahnhof, lokale Datumswerte)
    trains = [
        t for t in trains
        if t["dep_date"] is not None and p.start.isoformat() <= t["dep_date"] <= p.end.isoformat()
    ]

    # deduplizieren: eine Fahrt kann in zwei Monatsdateien auftauchen, weil die
    # Dateien die angrenzenden Randtage mitliefern
    uniq: dict[tuple, dict] = {}
    for t in trains:
        key = (t["ride_key"], t["dep_planned"], t["arr_planned"])
        uniq.setdefault(key, t)
    trains = sorted(uniq.values(), key=lambda t: (t["dep_planned"] or "", t["number"]))

    # Verspätungs-Filter (Listenansicht), Statistik aber über ALLE Fahrten
    for t in trains:
        t["cancelled"] = bool(t["dep_canceled"] or t["arr_canceled"])

    filtered = []
    for t in trains:
        if t["cancelled"]:
            if p.include_cancelled:
                filtered.append(t)
            continue
        d = t["delay_measure"]
        if d is not None and d >= p.min_delay:
            filtered.append(t)

    stats = _stats(trains, filtered, p)

    # Datenlücken der Quelle erkennen: Tage mit auffällig wenigen Abfahrten
    gap_days = _gap_days(trains, p.start, p.end)
    if gap_days:
        warnings.append(
            "Achtung: Die Datenquelle hat an folgenden Tagen offenbar Lücken "
            "(deutlich weniger Abfahrten als üblich): " + ", ".join(gap_days) +
            ". Ursache sind fehlende Crawling-Stunden im Datensatz; Statistiken für "
            "diese Tage sind verzerrt."
        )

    return {
        "trains": filtered,
        "stats": stats,
        "warnings": warnings,
        "range": {"start": p.start.isoformat(), "end": p.end.isoformat()},
        "used_months": months,
        "params": _params(from_st, to_st, types, p),
    }


def _params(from_st: dict, to_st: dict, types: list[str], p: QueryParams) -> dict:
    return {
        "from": from_st["n"],
        "to": to_st["n"],
        "from_eva": from_st["e"],
        "to_eva": to_st["e"],
        "types": types,
        "min_delay": p.min_delay,
        "include_cancelled": p.include_cancelled,
        "measure": p.measure,
        "source": p.source,
    }


def _gap_days(trains: list[dict], start: date, end: date) -> list[str]:
    """Tage im Zeitraum, an denen der Startbahnhof deutlich weniger Abfahrten hat als üblich.

    Der Hugging-Face-Datensatz wird stündlich von einem GitHub-Action-Cronjob befüllt;
    verpasste Läufe hinterlassen Lücken (im README des Datensatzes dokumentiert).
    """
    per_day: dict[str, int] = {}
    d = start
    while d <= end:
        per_day[d.isoformat()] = 0
        d += timedelta(days=1)
    for t in trains:
        if t["dep_date"] in per_day:
            per_day[t["dep_date"]] += 1
    counts = sorted(per_day.values())
    if len(counts) < 3:
        return []
    median = counts[len(counts) // 2]
    if median < 5:
        return []
    return [day for day, c in per_day.items() if c < median * 0.35]


def _minutes(a, b):
    if a is None or b is None:
        return None
    return round((b - a).total_seconds() / 60.0)


def _enrich(rec: dict, measure: str = "max") -> dict:
    dep_delay = _minutes(rec["dep_planned"], rec["dep_actual"])
    arr_delay = _minutes(rec["arr_planned"], rec["arr_actual"])
    if rec["dep_canceled"] or rec["arr_canceled"]:
        measure_val = None
    elif measure == "arrival":
        measure_val = arr_delay
    elif measure == "departure":
        measure_val = dep_delay
    else:
        vals = [v for v in (arr_delay, dep_delay) if v is not None]
        measure_val = max(vals) if vals else None
    rec.update(
        type=rec["train_type"],
        number=rec["train_number"],
        dep_delay=dep_delay,
        arr_delay=arr_delay,
        delay_measure=measure_val,
        delay_arrival=arr_delay,
        dep_planned=rec["dep_planned"].strftime("%Y-%m-%d %H:%M") if rec["dep_planned"] else None,
        dep_actual=rec["dep_actual"].strftime("%Y-%m-%d %H:%M") if rec["dep_actual"] else None,
        arr_planned=rec["arr_planned"].strftime("%Y-%m-%d %H:%M") if rec["arr_planned"] else None,
        arr_actual=rec["arr_actual"].strftime("%Y-%m-%d %H:%M") if rec["arr_actual"] else None,
        dep_date=rec["dep_planned"].strftime("%Y-%m-%d") if rec["dep_planned"] else None,
    )
    return rec


def _stats(all_trains: list[dict], listed: list[dict], p: QueryParams) -> dict:
    """Statistik über ALLE Fahrten der Strecke (nicht nur die gefilterten)."""
    operating = [t for t in all_trains if not t["cancelled"]]
    canceled = len(all_trains) - len(operating)
    delays = [t["delay_measure"] for t in operating if t["delay_measure"] is not None]
    arr = [t["arr_delay"] for t in operating if t["arr_delay"] is not None]
    dep = [t["dep_delay"] for t in operating if t["dep_delay"] is not None]
    n = len(delays)
    if n:
        s = sorted(delays)
        mean = sum(s) / n
        median = s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2
        p90 = s[min(n - 1, int(round(0.9 * (n - 1))))]
        maxd = s[-1]
        punctual = sum(1 for d in s if d <= 6)
    else:
        mean = median = p90 = maxd = None
        punctual = 0
    return {
        "matched": len(all_trains),
        "operating": len(operating),
        "listed": len(listed),
        "canceled": canceled,
        "mean": mean,
        "median": median,
        "p90": p90,
        "max": maxd,
        "pct_on_time_le6": (100.0 * punctual / n) if n else None,
        "mean_arrival": (sum(arr) / len(arr)) if arr else None,
        "mean_departure": (sum(dep) / len(dep)) if dep else None,
        "by_type": _count(all_trains),
    }


def _count(trains: list[dict]) -> dict:
    out: dict[str, int] = {}
    for t in trains:
        out[t["type"]] = out.get(t["type"], 0) + 1
    return out
