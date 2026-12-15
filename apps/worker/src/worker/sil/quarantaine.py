"""Quarantaine CSV : lecture, mise à jour sans doublon sur id_bon, dans un dépôt GitHub.

Le CSV vit dans le dépôt configuré par SIL_GITHUB_REPO/SIL_GITHUB_REF/SIL_QUARANTAINE_CSV_PATH ;
l'application externe d'opérateurs le lit en direct (raw ou API GitHub) pour compléter les bons
en quarantaine, puis déclenche finalisation_sil. Séparateur `;`, encodage UTF-8.
"""

import base64
import csv
import io
import json
from datetime import timedelta
from typing import Any

import mistralai.workflows as workflows
import structlog

logger = structlog.get_logger(__name__)

_API_BASE_URL = "https://api.github.com"
_STATUTS_REESSAYABLES = {409, 429, 500, 502, 503, 504}


def _configuration() -> tuple[str, str, str, str]:
    from env.sil import env as sil_env

    repo = sil_env.sil_github_repo.strip()
    jeton = (sil_env.sil_github_token or "").strip()
    if not repo or not jeton:
        raise workflows.WorkflowError(
            "quarantaine_non_configuree: SIL_GITHUB_REPO et SIL_GITHUB_TOKEN sont requis",
            non_retryable=True,
        )
    ref = sil_env.sil_github_ref.strip() or "main"
    chemin = sil_env.sil_quarantaine_csv_path.strip() or "quarantaine_sil.csv"
    return repo, ref, chemin, jeton


def _entetes(jeton: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {jeton}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


async def _get_csv(repo: str, ref: str, chemin: str, jeton: str) -> tuple[str | None, str | None]:
    """Contenu brut du CSV et sha du fichier, ou (None, None) si le fichier n'existe pas encore."""
    import httpx

    url = f"{_API_BASE_URL}/repos/{repo}/contents/{chemin}"
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            response = await client.get(url, params={"ref": ref}, headers=_entetes(jeton))
    except httpx.RequestError:
        raise workflows.WorkflowError("github_api_injoignable") from None
    if response.status_code == 404:
        return None, None
    if response.status_code != 200:
        raise _erreur_github(response.status_code)
    body = response.json()
    contenu = body.get("content")
    if body.get("encoding") == "base64" and contenu is not None:
        return base64.b64decode(contenu).decode("utf-8"), body.get("sha")
    return "", body.get("sha")


async def _put_csv(
    repo: str, ref: str, chemin: str, jeton: str, texte: str, sha: str | None, message: str
) -> None:
    import httpx

    url = f"{_API_BASE_URL}/repos/{repo}/contents/{chemin}"
    payload: dict[str, Any] = {
        "message": message,
        "content": base64.b64encode(texte.encode("utf-8")).decode("ascii"),
        "branch": ref,
    }
    if sha:
        payload["sha"] = sha
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            response = await client.put(url, json=payload, headers=_entetes(jeton))
    except httpx.RequestError:
        raise workflows.WorkflowError("github_api_injoignable") from None
    if response.status_code not in {200, 201}:
        raise _erreur_github(response.status_code)


def _erreur_github(statut: int) -> workflows.WorkflowError:
    return workflows.WorkflowError(
        f"github_http_{statut}",
        non_retryable=statut not in _STATUTS_REESSAYABLES,
    )


def parser_csv(texte: str) -> list[dict[str, str]]:
    """Parse le CSV de quarantaine en lignes dictionnaires ; ignore l'en-tête et les vides."""
    lignes = list(csv.reader(io.StringIO(texte), delimiter=";"))
    if not lignes:
        return []
    entete = lignes[0]
    return [dict(zip(entete, ligne)) for ligne in lignes[1:] if any(cellule.strip() for cellule in ligne)]


def composer_csv(lignes: list[dict[str, Any]]) -> str:
    """Sérialise les lignes de quarantaine en CSV (`;`, UTF-8, colonnes imposées)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\n")
    writer.writerow(_colonnes())
    for ligne in lignes:
        writer.writerow([_serialiser(ligne.get(colonne)) for colonne in _colonnes()])
    return buffer.getvalue()


def _colonnes() -> list[str]:
    from worker.sil.models import COLONNES_QUARANTAINE

    return COLONNES_QUARANTAINE


def _serialiser(valeur: Any) -> str:
    if valeur is None:
        return ""
    if isinstance(valeur, bool):
        return "true" if valeur else "false"
    if isinstance(valeur, list):
        return json.dumps(valeur, ensure_ascii=False)
    return str(valeur)


def defusionner_ligne(ligne: dict[str, str]) -> dict[str, Any]:
    """Reconstruit une ligne typée depuis ses valeurs CSV (listes JSON, booléens)."""
    def _liste(valeur: str) -> list[Any]:
        if not valeur.strip():
            return []
        try:
            donnees = json.loads(valeur)
        except ValueError:
            return [element for element in valeur.split(",") if element.strip()]
        return donnees if isinstance(donnees, list) else [donnees]

    def _booleen(valeur: str) -> bool | None:
        if not valeur.strip():
            return None
        return valeur.strip().lower() == "true"

    return {
        "id_bon": ligne.get("id_bon", ""),
        "horodatage": ligne.get("horodatage", ""),
        "fichier_scan": ligne.get("fichier_scan", ""),
        "statut": ligne.get("statut", ""),
        "champs_illisibles": _liste(ligne.get("champs_illisibles", "")),
        "patient_nom": ligne.get("patient_nom") or None,
        "patient_prenom": ligne.get("patient_prenom") or None,
        "date_naissance": ligne.get("date_naissance") or None,
        "prescripteur": ligne.get("prescripteur") or None,
        "date_demande": ligne.get("date_demande") or None,
        "examens_ou_actes": _liste(ligne.get("examens_ou_actes", "")),
        "examens_codes_nabm": _liste(ligne.get("examens_codes_nabm", "")),
        "examens_non_codes": _liste(ligne.get("examens_non_codes", "")),
        "urgent": _booleen(ligne.get("urgent", "")),
    }


@workflows.activity(
    name="sil-lire_ligne_quarantaine",
    start_to_close_timeout=timedelta(seconds=30),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
)
async def lire_ligne_quarantaine(id_bon: str) -> dict[str, Any] | None:
    """Renvoie la ligne de quarantaine typée d'un id_bon, ou None si absente."""
    repo, ref, chemin, jeton = _configuration()
    texte, _sha = await _get_csv(repo, ref, chemin, jeton)
    if not texte:
        return None
    for ligne in parser_csv(texte):
        if ligne.get("id_bon") == id_bon:
            return defusionner_ligne(ligne)
    return None


@workflows.activity(
    name="sil-maj_ligne_quarantaine",
    start_to_close_timeout=timedelta(seconds=30),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
)
async def maj_ligne_quarantaine(ligne: dict[str, Any]) -> dict[str, Any]:
    """Insère ou met à jour la ligne d'un id_bon (jamais de doublon) puis commite le CSV."""
    repo, ref, chemin, jeton = _configuration()
    id_bon = str(ligne.get("id_bon") or "")
    if not id_bon:
        raise workflows.WorkflowError("quarantaine_id_bon_manquant", non_retryable=True)

    texte, sha = await _get_csv(repo, ref, chemin, jeton)
    lignes: list[dict[str, Any]] = parser_csv(texte) if texte else []
    resultat = dict(ligne)
    remplacee = False
    for index, existante in enumerate(lignes):
        if existante.get("id_bon") == id_bon:
            fusion = {**existante, **{cle: valeur for cle, valeur in ligne.items() if valeur is not None}}
            lignes[index] = fusion
            resultat = fusion
            remplacee = True
            break
    if not remplacee:
        lignes.append(dict(ligne))

    nouveau_texte = composer_csv(lignes)
    if nouveau_texte != (texte or ""):
        await _put_csv(repo, ref, chemin, jeton, nouveau_texte, sha, f"quarantaine: mise à jour {id_bon}")
    return resultat
