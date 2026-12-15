"""Transcodage NABM : alias déterministe puis modèle local, jamais de code inventé.

Passe 1 : correspondance exacte sur texte normalisé (minuscules, sans accents) dans
``donnees/alias_nabm.csv``. Passe 2 : les non résolus partent au LLM local (endpoint
OpenAI-compatible, température 0) avec la table NABM complète dans le prompt, sans préfiltre.
La vérification « le code existe dans la table » reste faite ici, en Python : une réponse du
LLM hors liste est rejetée et l'examen part en ``examens_non_codes``.
"""

import csv
import json
import unicodedata
from datetime import timedelta
from pathlib import Path
from typing import Any

import mistralai.workflows as workflows
import structlog

from worker.sil.quarantaine import _configuration as _configuration_github
from worker.sil.quarantaine import _get_csv, _put_csv

logger = structlog.get_logger(__name__)

_TEMPERATURE = 0.0
_ERREURS_REESSAYABLES = {429, 500, 502, 503, 504}


def normaliser(texte: str) -> str:
    """Minuscules, sans accents ni ponctuation, espaces réduits — pour l'appariement d'alias."""
    sans_accents = unicodedata.normalize("NFD", texte).encode("ascii", "ignore").decode("ascii")
    return " ".join("".join(caractere for caractere in sans_accents.lower() if caractere.isalnum() or caractere == " ").split())


def _racine_depot() -> Path:
    """Racine du dépôt : le worker s'exécute depuis apps/worker ou /app, la table y vit."""
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").is_file() and (parent / "package.json").is_file():
            return parent
    return Path.cwd()


def charger_table(chemin: str) -> list[dict[str, str]]:
    """Table NABM (code;libelle), dans l'ordre du fichier."""
    fichier = _racine_depot() / chemin
    if not fichier.is_file():
        raise workflows.WorkflowError(
            f"table_nabm_introuvable: {chemin} n'existe pas dans le dépôt du worker",
            non_retryable=True,
        )
    with fichier.open(encoding="utf-8") as contenu:
        return [
            {"code": ligne["code"].strip(), "libelle": ligne["libelle"].strip()}
            for ligne in csv.DictReader(contenu, delimiter=";")
            if ligne.get("code") and ligne.get("libelle")
        ]


def charger_alias(chemin: str) -> dict[str, str]:
    """Alias normalisé -> code, depuis donnees/alias_nabm.csv."""
    fichier = _racine_depot() / chemin
    if not fichier.is_file():
        return {}
    with fichier.open(encoding="utf-8") as contenu:
        return {
            normaliser(ligne["alias"]): ligne["code"].strip()
            for ligne in csv.DictReader(contenu, delimiter=";")
            if ligne.get("alias") and ligne.get("code")
        }


def _appeler_llm(examens: list[str], table: list[dict[str, str]]) -> dict[str, Any]:
    """Appelle le modèle local (endpoint OpenAI-compatible) et renvoie le JSON brut décodé.

    Toute erreur réseau, HTTP ou de décodage lève WorkflowError : l'activité dégrade alors
    les examens en non codés (quarantaine) au lieu de bloquer le bon.
    """
    import httpx

    from env.nabm import env as nabm_env

    url = nabm_env.nabm_llm_url.strip()
    modele = nabm_env.nabm_llm_model.strip()
    if not url or not modele:
        raise workflows.WorkflowError(
            "nabm_llm_non_configure: NABM_LLM_URL et NABM_LLM_MODEL sont requis",
            non_retryable=True,
        )
    table_texte = "\n".join(f"{entree['code']};{entree['libelle']}" for entree in table)
    systeme = (
        "Tu es un codeur NABM strict. On te donne des examens prescrits et la table NABM "
        "officielle au format code;libelle. Pour chaque examen, choisis LE code dont le "
        "libellé correspond exactement ou est le synonyme médical certain du libellé prescrit. "
        "Si aucun libellé de la table ne correspond avec certitude, mets l'examen dans "
        "non_trouves. N'invente jamais un code absent de la table. Réponds uniquement avec un "
        'JSON valide {"codages":[{"examen":"...","code":"..."}],"non_trouves":["..."]}, sans '
        "texte autour ni balises Markdown."
    )
    utilisateur = (
        "Examens prescrits :\n"
        + "\n".join(f"- {examen}" for examen in examens)
        + "\n\nTable NABM :\n"
        + table_texte
    )
    try:
        response = httpx.post(
            f"{url.rstrip('/')}/chat/completions",
            json={
                "model": modele,
                "temperature": _TEMPERATURE,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": systeme},
                    {"role": "user", "content": utilisateur},
                ],
            },
            timeout=120,
        )
    except httpx.RequestError as erreur:
        raise workflows.WorkflowError(f"nabm_llm_injoignable: {erreur}") from None
    if response.status_code != 200:
        raise workflows.WorkflowError(
            f"nabm_llm_http_{response.status_code}",
            non_retryable=response.status_code not in _ERREURS_REESSAYABLES,
        )
    try:
        return json.loads(response.json()["choices"][0]["message"]["content"])
    except (KeyError, TypeError, ValueError) as erreur:
        raise workflows.WorkflowError(f"nabm_llm_json_invalide: {erreur}") from None


@workflows.activity(name="sil-coder_examens_nabm", start_to_close_timeout=timedelta(seconds=180), retry_policy_max_attempts=1)
async def coder_examens_nabm(examens: list[str]) -> dict[str, Any]:
    """Transcode chaque examen : alias puis LLM local ; renvoie codages + non_codes.

    Sortie : {"codages": [{"examen", "code", "libelle"}], "non_codes": [examens]}. Aucun
    échec réseau ne fait échouer l'activité : les examens non résolus partent en non_codes,
    donc en quarantaine côté workflow.
    """
    from env.nabm import env as nabm_env

    table = charger_table(nabm_env.nabm_table_path)
    codes_connus = {entree["code"]: entree["libelle"] for entree in table}
    alias = charger_alias(nabm_env.nabm_alias_path)

    codages: list[dict[str, str]] = []
    non_resolus: list[str] = []
    for examen in examens:
        code = alias.get(normaliser(examen))
        if code and code in codes_connus:
            codages.append({"examen": examen, "code": code, "libelle": codes_connus[code]})
        else:
            non_resolus.append(examen)

    if non_resolus:
        try:
            brut = _appeler_llm(non_resolus, table)
        except workflows.WorkflowError as erreur:
            logger.warning("transcodage_nabm_degrade", raison=str(erreur), examens=non_resolus)
        else:
            restants: list[str] = []
            pour_llm = {normaliser(examen): examen for examen in non_resolus}
            for codage in brut.get("codages", []) if isinstance(brut, dict) else []:
                code = str(codage.get("code", "")).strip()
                examen = pour_llm.get(normaliser(str(codage.get("examen", ""))))
                if examen and code in codes_connus:
                    codages.append({"examen": examen, "code": code, "libelle": codes_connus[code]})
                    pour_llm.pop(normaliser(examen), None)
            restants = list(pour_llm.values())
            non_resolus = restants

    return {"codages": codages, "non_codes": non_resolus}


@workflows.activity(name="sil-valider_codes_nabm", start_to_close_timeout=timedelta(seconds=30), retry_policy_max_attempts=1)
async def valider_codes_nabm(codages: list[dict[str, str]]) -> list[str]:
    """Codes refusés : ceux qui ne figurent pas dans la table NABM du dépôt."""
    from env.nabm import env as nabm_env

    codes_connus = {entree["code"] for entree in charger_table(nabm_env.nabm_table_path)}
    return [codage.get("code", "") for codage in codages if codage.get("code", "") not in codes_connus]


@workflows.activity(name="sil-enrichir_alias_nabm", start_to_close_timeout=timedelta(seconds=30), retry_policy_max_attempts=1)
async def enrichir_alias_nabm(codages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Ajoute au fichier d'alias du dépôt (via GitHub) les correspondances apprises.

    Retourne les lignes réellement ajoutées ; commit supprimé si aucune nouvelle ligne.
    """
    from env.nabm import env as nabm_env

    repo, ref, _chemin_quarantaine, jeton = _configuration_github()
    chemin_alias = nabm_env.nabm_alias_path.strip() or "donnees/alias_nabm.csv"
    texte, sha = await _get_csv(repo, ref, chemin_alias, jeton)
    existants = {normaliser(ligne.get("alias", "")) for ligne in csv.DictReader(texte.splitlines(), delimiter=";")} if texte else set()

    nouvelles: list[dict[str, str]] = []
    for codage in codages:
        alias = codage.get("examen", "").strip()
        code = codage.get("code", "").strip()
        if alias and code and normaliser(alias) not in existants:
            nouvelles.append({"alias": alias, "code": code})
            existants.add(normaliser(alias))
    if not nouvelles:
        return []

    import io

    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\n")
    writer.writerow(["alias", "code"])
    if texte:
        lignes = [ligne for ligne in csv.reader(texte.splitlines(), delimiter=";") if ligne]
        if lignes and lignes[0][:2] == ["alias", "code"]:
            for ligne in lignes[1:]:
                if any(cellule.strip() for cellule in ligne):
                    writer.writerow(ligne)
    for nouvelle in nouvelles:
        writer.writerow([nouvelle["alias"], nouvelle["code"]])
    await _put_csv(repo, ref, chemin_alias, jeton, buffer.getvalue(), sha, "alias NABM appris depuis les finalisations")
    return nouvelles
