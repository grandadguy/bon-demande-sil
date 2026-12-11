"""Application opérateur FastAPI : quarantaine -> champs corrigés -> JSON final SIL.

Écoute sur localhost uniquement ; aucune authentification (prototype, données fictives).
"""

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from app_operator import csv_quarantaine, finalisation
from worker.sil.models import ChampsCorriges

app = FastAPI(title="Opérateur quarantaine SIL")
_INDEX_PATH = Path(__file__).parent / "static" / "index.html"


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(_INDEX_PATH)


@app.get("/api/quarantaine")
async def quarantaine() -> dict:
    try:
        texte = await csv_quarantaine.lire_csv()
    except RuntimeError as erreur:
        raise HTTPException(status_code=500, detail=str(erreur)) from None
    return {"lignes": csv_quarantaine.construire_vue(texte)}


@app.post("/api/finaliser")
async def finaliser(demande: ChampsCorriges) -> dict:
    try:
        return await finalisation.demarrer_finalisation(demande)
    except RuntimeError as erreur:
        raise HTTPException(status_code=500, detail=str(erreur)) from None
    except Exception as erreur:
        raise HTTPException(
            status_code=502,
            detail=f"finalisation_sil a échoué : {type(erreur).__name__}: {erreur}",
        ) from None
