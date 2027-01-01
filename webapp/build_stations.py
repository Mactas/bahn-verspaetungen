#!/usr/bin/env python3
"""Erzeugt den Bahnhofsindex ``stations.json`` (Name, EVA-Nummern, Halte-Zähler).

Der Index wird aus den Hugging-Face-Monatsdateien abgeleitet und ist **nicht** im
Repository (er ist ~330 kB und ändert sich mit jedem Monat). Einmalig ausführen:

    python3 webapp/build_stations.py 2026-10 2026-11

Danach funktionieren Bahnhofssuche (Server) und ``standalone/build.py``.
Alternativ erzeugt der Server die Datei beim ersten Start selbst.

Ausgabeformat: Liste von Objekten, absteigend nach Zahl der Fernverkehrshalte:
    [{"n": "Frankfurt (Main) Hbf", "e": ["08000105", "08098105"], "l": 13793, "s": 116669}, ...]
      n = Name, e = alle EVA-Nummern dieses Namens, l = Halte von ICE/IC/EC/ECE,
      s = alle Halte (zur Sortierung/Anzeige).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import core  # noqa: E402  (nutzt CACHE_DIR / ensure_month)

OUT = HERE / "stations.json"


def build(months: list[str]) -> list[dict]:
    merged: dict[tuple[str, str], dict] = {}
    con = duckdb.connect()
    try:
        for m in months:
            path = core.ensure_month(m)
            rows = con.execute(f"""
                SELECT eva, station_name, count(*) AS stops,
                       sum(CASE WHEN train_type IN ('ICE','IC','EC','ECE') THEN 1 ELSE 0 END) AS ld
                FROM read_parquet(?)
                WHERE station_name IS NOT NULL
                GROUP BY 1, 2
            """, [str(path)]).fetchall()
            for eva, name, stops, ld in rows:
                d = merged.setdefault((eva, name), {"e": eva, "n": name, "s": 0, "l": 0})
                d["s"] += int(stops)
                d["l"] += int(ld or 0)
    finally:
        con.close()

    # gleiche Namen zusammenfassen (ein Bahnhof kann mehrere EVA-Nummern haben)
    by_name: dict[str, dict] = {}
    for d in merged.values():
        g = by_name.setdefault(d["n"], {"n": d["n"], "e": [], "l": 0, "s": 0})
        g["e"].append(d["e"])
        g["l"] += d["l"]
        g["s"] += d["s"]
    out = sorted(by_name.values(), key=lambda x: (-x["l"], x["n"]))
    for o in out:
        o["e"] = sorted(set(o["e"]))
    return out


def main() -> int:
    months = sys.argv[1:] or core.available_months()[-2:]
    print("Monate:", ", ".join(months))
    data = build(months)
    OUT.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(f"{OUT}: {len(data)} Bahnhöfe, {OUT.stat().st_size/1024:.0f} kB")
    print("  davon mit Fernverkehr:", sum(1 for d in data if d["l"] > 0))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
