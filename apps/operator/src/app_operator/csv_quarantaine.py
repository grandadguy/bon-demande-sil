"""Lecture du CSV de quarantaine depuis GitHub et construction de la vue opérateur.

Le dépôt étant public en prototype, la lecture passe par l'URL raw sans jeton ; un jeton
(``GITHUB_TOKEN`` ou le secret workspace ``SIL_GITHUB_TOKEN``) est utilisé si disponible,
pour un dépôt privé. L'application ne lit que : l'écriture du CSV reste au workflow.
"""

import os
from typing import Any

import httpx

from worker.sil.models import champs_manquants_completude
from worker.sil.quarantaine import defusionner_ligne, parser_csv

_RAW_BASE_URL = "https://raw.githubusercontent.com"


def configuration() -> tuple[str, str, str, str | None]:
    from env.sil import env as sil_env

    repo = sil_env.sil_github_repo.strip()
    if not repo:
        raise RuntimeError(
            "SIL_GITHUB_REPO n'est pas configuré : indiquez owner/name dans le .env ou un "
            "secret workspace du même nom"
        )
    jeton = (
        os.environ.get("GITHUB_TOKEN", "").strip()
        or (sil_env.sil_github_token or "").strip()
        or None
    )
    ref = sil_env.sil_github_ref.strip() or "main"
    chemin = sil_env.sil_quarantaine_csv_path.strip() or "quarantaine_sil.csv"
    return repo, ref, chemin, jeton


async def lire_csv() -> str:
    """Contenu brut du CSV, ou chaîne vide si le fichier n'existe pas encore."""
    repo, ref, chemin, jeton = configuration()
    url = f"{_RAW_BASE_URL}/{repo}/{ref}/{chemin}"
    entetes = {"Authorization": f"Bearer {jeton}"} if jeton else {}
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            response = await client.get(url, headers=entetes)
    except httpx.RequestError as erreur:
        raise RuntimeError(f"github_injoignable: {erreur}") from None
    if response.status_code == 404:
        return ""
    if response.status_code != 200:
        raise RuntimeError(f"lecture_csv_http_{response.status_code}")
    return response.text


def construire_vue(texte_csv: str) -> list[dict[str, Any]]:
    """Lignes typées en quarantaine, avec la liste à jour des champs manquants."""
    vues: list[dict[str, Any]] = []
    for ligne in parser_csv(texte_csv):
        typée = defusionner_ligne(ligne)
        if typée.get("statut") != "QUARANTAINE":
            continue
        illisibles = typée.get("champs_illisibles") or []
        manquants = list(
            dict.fromkeys(
                illisibles
                + champs_manquants_completude(
                    patient_nom=typée.get("patient_nom"),
                    date_naissance=typée.get("date_naissance"),
                    examens_ou_actes=typée.get("examens_ou_actes"),
                )
            )
        )
        vues.append({**typée, "champs_manquants": manquants})
    return vues
