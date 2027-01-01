"""Formular-Vorlage für die Fahrgastrechte (offizielles DB-PDF).

Die Vorlage ist ein fremdes Dokument (~92 kB) und wird deshalb **nicht** im
Repository gehalten, sondern bei Bedarf von der offiziellen URL geladen und
lokal zwischengespeichert – genau wie die Parquet-Monatsdateien.

    python3 webapp/fgform.py            # Vorlage laden
"""

from __future__ import annotations

import hashlib
import sys
import urllib.error
import urllib.request
from pathlib import Path

FORM_URL = ("https://cms.static-bahn.de/wmedia/redaktion/aushaenge/fahrgastrechte/"
            "Fahrgastrechte-Formular_deutsch-feb25-2.pdf")

# SHA-1 der Fassung "Formular 2025 (ME/08/25)", gegen die das Füllen getestet ist.
# Ändert die DB das Formular, schlägt der Check fehl – dann muss die Feldlogik in
# fahrgastrechte.js gegen das neue Formular geprüft werden.
EXPECTED_SHA1 = "a4bf1af9d8a71fd9f17c693dbed22a9bab596da9"

TEMPLATE_NAME = "fahrgastrechte_formular_vorlage.pdf"
STATIC_DIR = Path(__file__).resolve().parent / "static"


def template_path() -> Path:
    return STATIC_DIR / TEMPLATE_NAME


def ensure_template(force: bool = False) -> Path:
    """Lädt das Formular, falls es fehlt. Prüft die SHA-1 der erwarteten Fassung."""
    dst = template_path()
    if dst.exists() and dst.stat().st_size > 0 and not force:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".pdf.part")
    try:
        with urllib.request.urlopen(FORM_URL, timeout=60) as resp:
            data = resp.read()
        tmp.write_bytes(data)
        tmp.replace(dst)
    except urllib.error.HTTPError as e:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Formular-Vorlage nicht abrufbar: HTTP {e.code}") from None
    except Exception as e:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Formular-Vorlage nicht abrufbar: {type(e).__name__}: {e}") from None
    return dst


def template_sha1() -> str:
    return hashlib.sha1(template_path().read_bytes()).hexdigest()


def check_template() -> tuple[bool, str]:
    """(passt, sha1) – passt=False, wenn der Datensatz eine andere Fassung geliefert hat."""
    sha = template_sha1()
    return sha == EXPECTED_SHA1, sha


def template_bytes() -> bytes:
    """Bytes der Vorlage (lädt sie bei Bedarf)."""
    path = ensure_template()
    return path.read_bytes()


def main() -> int:
    path = ensure_template(force=True)
    ok, sha = check_template()
    print(f"{path}  ({path.stat().st_size/1024:.0f} kB)  sha1={sha}")
    if not ok:
        print("WARNUNG: andere Formular-Fassung als getestet "
              f"(erwartet {EXPECTED_SHA1}).", file=sys.stderr)
        return 1
    print("Fassung passt zur getesteten Feldlogik.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
