#!/usr/bin/env python3
"""Baut die eigenständige HTML-Datei (verspaetungen_browser.html).

Alles wird inline eingebettet, damit die Datei per Doppelklick (file://) läuft:
  * hyparquet + hyparquet-compressors (Parquet-Reader im Browser, MIT)  -> iife Bundle
  * pdf-lib (PDF-Formulare füllen, MIT)                                  -> iife Bundle
  * Bahnhofsindex (stations.json)
  * Formular-Vorlage (fahrgastrechte_formular_vorlage.pdf) als base64
  * browser-core.js (Abfragelogik) + fahrgastrechte.js (Formular ausfüllen)
  * template.html (Oberfläche)

Voraussetzung: node + npm sowie die npm-Pakete hyparquet, hyparquet-compressors, esbuild.
Ausführen:
    python3 webapp/standalone/build.py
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
PDFLIB_VERSION = "1.17.1"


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


def build_pdflib_bundle(out: Path) -> None:
    """Bündelt pdf-lib per esbuild zu einem IIFE (global PDFLib)."""
    with tempfile.TemporaryDirectory(prefix="pdflib_") as tmp:
        tmpdir = Path(tmp)
        (tmpdir / "entry.mjs").write_text("export * from 'pdf-lib'\n", encoding="utf-8")
        print("npm install pdf-lib …")
        run(["npm", "install", "--no-audit", "--no-fund", "--silent",
             f"pdf-lib@{PDFLIB_VERSION}", "esbuild"], cwd=tmpdir)
        run(["npx", "esbuild", str(tmpdir / "entry.mjs"), "--bundle",
             "--format=iife", "--global-name=PDFLib", "--minify",
             f"--outfile={out}"], cwd=tmpdir)


def main() -> int:
    template = (HERE / "template.html").read_text(encoding="utf-8")
    core = (HERE / "browser-core.js").read_text(encoding="utf-8")
    fgform = (WEBAPP / "static" / "fahrgastrechte.js").read_text(encoding="utf-8")

    # Formular-Vorlage: liegt nicht im Repository (~92 kB, fremdes Dokument) ->
    # bei Bedarf von der offiziellen DB-URL laden (siehe webapp/fgform.py)
    sys.path.insert(0, str(WEBAPP))
    import fgform as _fgform
    _fgform.ensure_template()
    fgtpl = _fgform.template_bytes()
    ok, sha = _fgform.check_template()
    if not ok:
        print(f"WARNUNG: Formular-Fassung weicht ab (sha1={sha}, erwartet {_fgform.EXPECTED_SHA1}).",
              file=sys.stderr)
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

    pdflib_file = WEBAPP / "static" / "pdf-lib.bundle.js"
    if not pdflib_file.exists() or "--rebuild-lib" in sys.argv:
        build_pdflib_bundle(pdflib_file)
    pdflib = pdflib_file.read_text(encoding="utf-8")

    import base64
    fgtpl_b64 = base64.b64encode(fgtpl).decode("ascii")

    for name, text in (("bundle", bundle), ("stations", compact), ("core", core),
                       ("pdflib", pdflib), ("fgform", fgform)):
        if "</script" in text.lower():
            print(f"WARNUNG: {name} enthält '</script' – wird escaped.")
    bundle = bundle.replace("</script", "<\\/script")
    compact = compact.replace("</script", "<\\/script")
    core = core.replace("</script", "<\\/script")
    pdflib = pdflib.replace("</script", "<\\/script")
    fgform = fgform.replace("</script", "<\\/script")

    out_html = HERE / "verspaetungen_browser.html"
    html = (template
            .replace("<script>/*__HY__*/</script>", "<script>" + bundle + "</script>")
            .replace("<script>/*__PDFLIB__*/</script>", "<script>" + pdflib + "</script>")
            .replace("<script>/*__FGCORE__*/</script>", "<script>" + fgform + "</script>")
            .replace("<script>/*__FGTEMPLATE__*/</script>",
                     "<script>window.__FGTEMPLATE_B64__=\"" + fgtpl_b64 + "\";</script>")
            .replace("<script>/*__STATIONS__*/</script>",
                     "<script>window.__STATIONS__=" + compact + ";</script>")
            .replace("<script>/*__CORE__*/</script>", "<script>" + core + "</script>"))
    out_html.write_text(html, encoding="utf-8")
    size = out_html.stat().st_size
    print(f"fertig: {out_html}  ({size/1024:.0f} kB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
