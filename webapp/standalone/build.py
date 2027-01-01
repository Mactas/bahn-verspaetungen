#!/usr/bin/env python3
"""Baut die eigenständige HTML-Datei (verspaetungen_browser.html).

Alles wird inline eingebettet, damit die Datei per Doppelklick (file://) läuft:
  * hyparquet + hyparquet-compressors (Parquet-Reader im Browser, MIT)  -> iife Bundle
  * Bahnhofsindex (stations.json)
  * browser-core.js (Abfragelogik)
  * template.html (Oberfläche)

Voraussetzung: node + npm sowie die npm-Pakete hyparquet, hyparquet-compressors, esbuild.
Ausführen:
    python3 webapp/standalone/build.py
    python3 webapp/standalone/build.py --rebuild-lib   # lädt hyparquet neu
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEBAPP = HERE.parent

HYPARQUET_VERSION = "1.35.4"
COMPRESSORS_VERSION = "1.1.6"


def run(cmd, cwd=None, check=True, capture=False):
    print("+", " ".join(str(c) for c in cmd) if isinstance(cmd, list) else cmd)
    return subprocess.run(
        cmd, cwd=cwd, check=check, text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,
    )


def build_hyparquet_bundle(out: Path) -> None:
    """Bündelt hyparquet + compressors per esbuild zu einem IIFE (global HY)."""
    with tempfile.TemporaryDirectory(prefix="hydbuild_") as tmp:
        tmpdir = Path(tmp)
        entry = tmpdir / "entry.mjs"
        entry.write_text(
            "export * from 'hyparquet'\n"
            "export { compressors } from 'hyparquet-compressors'\n",
            encoding="utf-8",
        )
        print("npm install …")
        run(["npm", "install", "--no-audit", "--no-fund", "--silent",
             f"hyparquet@{HYPARQUET_VERSION}",
             f"hyparquet-compressors@{COMPRESSORS_VERSION}",
             "esbuild"], cwd=tmpdir)
        print("esbuild …")
        run(["npx", "esbuild", str(entry), "--bundle", "--format=iife",
             "--global-name=HY", "--minify", f"--outfile={out}"], cwd=tmpdir)


def main() -> int:
    template = (HERE / "template.html").read_text(encoding="utf-8")
    core = (HERE / "browser-core.js").read_text(encoding="utf-8")
    stations_src = WEBAPP / "stations.json"
    if not stations_src.exists():
        print("stations.json fehlt – bitte zuerst erzeugen:\n"
              "    python3 webapp/build_stations.py 2026-10 2026-11", file=sys.stderr)
        return 2
    stations = json.loads(stations_src.read_text(encoding="utf-8"))
    compact = json.dumps([[s["n"], s["e"]] for s in stations],
                         ensure_ascii=False, separators=(",", ":"))

    bundle_file = HERE / "hyparquet.bundle.js"
    if not bundle_file.exists() or "--rebuild-lib" in sys.argv:
        build_hyparquet_bundle(bundle_file)
    bundle = bundle_file.read_text(encoding="utf-8")

    for name, text in (("bundle", bundle), ("stations", compact), ("core", core)):
        if "</script" in text.lower():
            print(f"WARNUNG: {name} enthält '</script' – wird escaped.")
    bundle = bundle.replace("</script", "<\\/script")
    compact = compact.replace("</script", "<\\/script")
    core = core.replace("</script", "<\\/script")

    out_html = HERE / "verspaetungen_browser.html"
    html = (template
            .replace("<script>/*__HY__*/</script>", "<script>" + bundle + "</script>")
            .replace("<script>/*__STATIONS__*/</script>",
                     "<script>window.__STATIONS__=" + compact + ";</script>")
            .replace("<script>/*__CORE__*/</script>", "<script>" + core + "</script>"))
    out_html.write_text(html, encoding="utf-8")
    size = out_html.stat().st_size
    print(f"fertig: {out_html}  ({size/1024:.0f} kB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
