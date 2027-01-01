"""FastAPI-Server für das Verspätungs-Browsertool.

Start:
    cd webapp
    python3 -m uvicorn app:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import core

BASE_DIR = Path(__file__).resolve().parent
app = FastAPI(title="Bahnstrecke: verspätete Züge", version="1.1")

# Die eigenständige HTML-Datei (standalone/, Origin "null" bei file://) soll die
# Mobilithek-Quelle über diesen Server nutzen können; Hugging Face läuft direkt im Browser.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_origin_regex=".*",
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Job-Verwaltung (einfach, im Prozess)
# ---------------------------------------------------------------------------

JOBS: dict[str, dict] = {}
_jobs_lock = threading.Lock()


class QueryRequest(BaseModel):
    from_station: str = Field(..., description="Name des Startbahnhofs (wie in stations.json)")
    to_station: str = Field(..., description="Name des Zielbahnhofs")
    start_date: str = Field(..., description="YYYY-MM-DD")
    end_date: str = Field(..., description="YYYY-MM-DD")
    train_types: list[str] = Field(default_factory=lambda: ["ICE", "IC"])
    min_delay: int = Field(1, ge=0, le=600, description="Mindestverspätung in Minuten")
    include_cancelled: bool = False
    measure: str = Field("max", description="arrival | departure | max")
    source: str = Field("huggingface", description="huggingface | mobilithek")
    mobilithek_user: str | None = Field(None, description="Mobilithek-Login (nur falls source=mobilithek)")
    mobilithek_password: str | None = Field(None, description="Mobilithek-Passwort (wird nie gespeichert)")


def _parse_date(s: str, label: str) -> date:
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise HTTPException(400, f"{label}: ungültiges Datum '{s}' (erwartet YYYY-MM-DD)")


def _validate(req: QueryRequest) -> core.QueryParams:
    start = _parse_date(req.start_date, "Startdatum")
    end = _parse_date(req.end_date, "Enddatum")
    if end < start:
        raise HTTPException(400, "Enddatum liegt vor dem Startdatum.")
    if (end - start).days > 400:
        raise HTTPException(400, "Zeitraum zu groß (max. 400 Tage).")
    if req.from_station == req.to_station:
        raise HTTPException(400, "Start- und Zielbahnhof sind identisch.")
    if req.measure not in ("arrival", "departure", "max"):
        raise HTTPException(400, "measure muss arrival, departure oder max sein.")
    if req.source not in ("huggingface", "mobilithek"):
        raise HTTPException(400, "source muss huggingface oder mobilithek sein.")
    if req.source == "mobilithek" and not (req.mobilithek_user and req.mobilithek_password):
        raise HTTPException(400, "Für Mobilithek bitte E-Mail und Passwort angeben.")
    kinds = [t for t in req.train_types if t in core.ALLOWED_TYPES]
    if not kinds:
        raise HTTPException(400, "Mindestens eine Zugart auswählen.")
    return core.QueryParams(
        from_name=req.from_station,
        to_name=req.to_station,
        start=start,
        end=end,
        types=kinds,
        min_delay=req.min_delay,
        include_cancelled=req.include_cancelled,
        measure=req.measure,
        source=req.source,
        mob_user=req.mobilithek_user,
        mob_password=req.mobilithek_password,
    )


def _run_job(job_id: str, params: core.QueryParams):
    job = JOBS[job_id]

    def progress(frac: float, text: str):
        job["progress"] = max(0.0, min(1.0, frac))
        job["message"] = text

    try:
        result = core.query(params, progress_cb=progress)
        job["result"] = result
        job["progress"] = 1.0
        job["message"] = f"{len(result['trains'])} Treffer"
        job["status"] = "done"
    except core.MobilithekAccessError as exc:
        job["status"] = "error"
        job["error"] = str(exc)
        job["error_code"] = "mobilithek_access"
        job["message"] = "Mobilithek-Zugriff nicht möglich"
    except Exception as exc:  # noqa: BLE001
        job["status"] = "error"
        job["error"] = f"{type(exc).__name__}: {exc}"
        job["message"] = "Fehler"
    job["finished"] = time.time()


@app.post("/api/query")
def start_query(req: QueryRequest):
    params = _validate(req)
    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = {
        "id": job_id,
        "status": "running",
        "progress": 0.0,
        "message": "Start …",
        "created": time.time(),
    }
    threading.Thread(target=_run_job, args=(job_id, params), daemon=True).start()
    return {"job_id": job_id}


@app.get("/api/job/{job_id}")
def job_status(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Job unbekannt.")
    out = {k: v for k, v in job.items() if k not in ("result",)}
    out["has_result"] = "result" in job
    return out


@app.get("/api/job/{job_id}/result")
def job_result(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Job unbekannt.")
    if job["status"] == "running":
        raise HTTPException(409, "Job läuft noch.")
    if job["status"] == "error":
        raise HTTPException(500, job.get("error", "Unbekannter Fehler"))
    return JSONResponse(job["result"])


@app.get("/api/stations")
def api_stations(q: str = "", limit: int = 20):
    return core.find_stations(q, limit=min(max(limit, 1), 100))


@app.get("/api/meta")
def api_meta():
    months = core.available_months()
    return {
        "months": months,
        "cached_months": core.cached_months(),
        "cache_dir": str(core.CACHE_DIR),
        "train_types": core.ALLOWED_TYPES,
        "source": "https://huggingface.co/datasets/piebro/deutsche-bahn-data",
        "timezone": "Europe/Berlin (deutsche Ortszeit, wie von der DB-API geliefert)",
        "sources": _sources_info(),
    }


def _sources_info() -> dict:
    """Beschreibt die verfügbaren Datenquellen (ohne Zugangsdaten)."""
    return {
        "huggingface": {
            "label": "Hugging Face (Standard)",
            "detail": "CC BY 4.0, monatliche Parquet-Dateien 2024-07 bis 2026-11, ohne Anmeldung",
            "needs_credentials": False,
            "months_cached": core.cached_months(),
        },
        "mobilithek": {
            "label": "Mobilithek (Bahn-Vorhersage)",
            "detail": "ODbL, Jahres-Archive 2021–2025 (~56 GB), Abonnement nötig, Login mit Mobilithek-Zugangsdaten",
            "needs_credentials": True,
            "months_cached": core.mobilithek.normalized_months(core.CACHE_DIR),
        },
    }


@app.post("/api/mobilithek/status")
def api_mobilithek_status(payload: dict):
    """Prüft Login + Freigabe des Angebots und listet die Jahres-Archive."""
    user = (payload or {}).get("user") or ""
    password = (payload or {}).get("password") or ""
    if not user or not password:
        raise HTTPException(400, "Bitte E-Mail und Passwort angeben.")
    try:
        import mobilithek
        token = mobilithek.login(user, password)
        acc = mobilithek.access_info(token)
        files = mobilithek.offer_files(token)
        return {
            "ok": True,
            "accessible": acc.get("accessible", False),
            "files": [{"name": f.name, "size": f.size, "year": f.year} for f in files],
            "total_bytes": sum(f.size for f in files),
            "cached_months": core.mobilithek.normalized_months(core.CACHE_DIR),
        }
    except mobilithek.MobilithekError as exc:
        raise HTTPException(502 if exc.code is None else 401, str(exc))


# ---------------------------------------------------------------------------
# Statische Dateien
# ---------------------------------------------------------------------------

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.get("/api/fahrgastrechte/vorlage")
def fg_vorlage():
    """Liefert das offizielle DB-Formular (Vorlage) als PDF.

    Die Datei liegt nicht im Repository (~92 kB, fremdes Dokument) und wird beim
    ersten Aufruf von der offiziellen URL geladen (siehe fgform.py).
    """
    import fgform
    try:
        data = fgform.template_bytes()
    except RuntimeError as exc:
        raise HTTPException(503, str(exc))
    return Response(content=data, media_type="application/pdf",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/")
def index():
    return FileResponse(BASE_DIR / "static" / "index.html")
