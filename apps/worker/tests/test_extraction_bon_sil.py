"""Tests du prototype extraction_bon_sil / finalisation_sil sur données de test fictives.

Le scan, l'OCR et les réponses du modèle sont simulés ; les appels GitHub sont interceptés
(``_get_csv``/``_put_csv``), donc aucun effet externe n'a lieu.
"""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from mistralai.workflows.testing import create_test_worker

from worker.sil import extraction, quarantaine
from worker.sil.models import (
    STATUT_ENVOYE_SIL,
    STATUT_PRET_ENVOI_SIL,
    STATUT_QUARANTAINE,
    BonDemandeInput,
    ChampsCorriges,
    COLONNES_QUARANTAINE,
)
from worker.sil.quarantaine import composer_csv, parser_csv
from worker.workflows.extraction_bon_sil import ExtractionBonSil
from worker.workflows.finalisation_sil import FinalisationSil

SCAN_PDF = "https://scans.example.org/bons/BON-0001.pdf"
EXECUTION_TIMEOUT = timedelta(seconds=20)

JSON_COMPLET = json.dumps(
    {
        "patient_nom": "Martin",
        "patient_prenom": "Claire",
        "date_naissance": "1980-03-15",
        "prescripteur": "Dr Bernard",
        "date_demande": "2026-12-01",
        "examens_ou_actes": ["NFS", "Glycémie à jeun"],
        "urgent": False,
        "champs_illisibles": [],
    },
    ensure_ascii=False,
)

ENTETE_CSV = ";".join(COLONNES_QUARANTAINE)


def _reponse_llm(contenu: str) -> SimpleNamespace:
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=contenu))])


def _reponse_ocr(pages: list[str]) -> SimpleNamespace:
    return SimpleNamespace(pages=[SimpleNamespace(markdown=page) for page in pages])


@pytest.fixture
def github_fictif(monkeypatch: pytest.MonkeyPatch):
    """Intercepte la configuration et les appels GitHub du module quarantaine."""
    etat = SimpleNamespace(
        csv_existant=None,
        contenus_ecrits=[],
        appels_get=0,
        appels_put=0,
    )

    async def _get_csv(repo: str, ref: str, chemin: str, jeton: str):
        etat.appels_get += 1
        if etat.csv_existant is None:
            return None, None
        return etat.csv_existant, "sha-fictif"

    async def _put_csv(repo: str, ref: str, chemin: str, jeton: str, texte: str, sha, message: str):
        etat.appels_put += 1
        etat.contenus_ecrits.append(texte)

    def _configuration():
        return "acme/bons-fictifs", "main", "quarantaine_sil.csv", "jeton-fictif"

    monkeypatch.setattr(quarantaine, "_configuration", _configuration)
    monkeypatch.setattr(quarantaine, "_get_csv", _get_csv)
    monkeypatch.setattr(quarantaine, "_put_csv", _put_csv)
    return etat


@pytest.fixture
def scan_fictif(monkeypatch: pytest.MonkeyPatch):
    """Simule Mistral OCR sur un scan de bon de demande fictif."""
    async def _ocr(request):
        return _reponse_ocr(["# Bon de demande\n\nScan fictif lisible."])

    monkeypatch.setattr(extraction, "mistralai_ocr", _ocr)


def _branche_llm(monkeypatch: pytest.MonkeyPatch, reponse: str) -> None:
    async def _chat(request):
        return _reponse_llm(reponse)

    monkeypatch.setattr(extraction, "mistralai_chat_complete", _chat)


async def _executer(temporal_env, nom_workflow: str, entree: dict) -> dict:
    handle = await temporal_env.client.start_workflow(
        nom_workflow,
        entree,
        id=f"test-{nom_workflow}-{entree.get('id_bon', 'x')}",
        task_queue="test-task-queue",
        execution_timeout=EXECUTION_TIMEOUT,
    )
    return await asyncio.wait_for(handle.result(), timeout=25)


async def _worker_avec_activites(temporal_env):
    async with create_test_worker(
        temporal_env,
        workflows=[ExtractionBonSil, FinalisationSil],
        activities=[
            extraction.ocr_scan,
            extraction.extraire_champs_llm,
            extraction.journaliser_echec,
            quarantaine.lire_ligne_quarantaine,
            quarantaine.maj_ligne_quarantaine,
        ],
    ):
        yield


@pytest.fixture
async def worker(temporal_env):
    async for _ in _worker_avec_activites(temporal_env):
        yield


async def test_bon_complet_pret_envoi_sil(temporal_env, worker, github_fictif, scan_fictif, monkeypatch):
    _branche_llm(monkeypatch, JSON_COMPLET)
    resultat = await _executer(
        temporal_env,
        "extraction_bon_sil",
        BonDemandeInput(id_bon="BON-0001", fichier_scan=SCAN_PDF).model_dump(),
    )
    assert resultat["statut"] == STATUT_PRET_ENVOI_SIL
    assert resultat["payload_sil"] == {
        "id_bon": "BON-0001",
        "statut_sil": STATUT_PRET_ENVOI_SIL,
        "patient_nom": "Martin",
        "patient_prenom": "Claire",
        "date_naissance": "1980-03-15",
        "prescripteur": "Dr Bernard",
        "date_demande": "2026-12-01",
        "examens_ou_actes": ["NFS", "Glycémie à jeun"],
        "urgent": False,
    }
    assert github_fictif.appels_put == 0


async def test_champ_illisible_va_en_quarantaine(temporal_env, worker, github_fictif, scan_fictif, monkeypatch):
    _branche_llm(
        monkeypatch,
        json.dumps(
            {
                "patient_nom": "Martin",
                "patient_prenom": "Claire",
                "date_naissance": "1980-03-15",
                "prescripteur": None,
                "date_demande": None,
                "examens_ou_actes": ["NFS"],
                "urgent": None,
                "champs_illisibles": ["prescripteur", "date_demande"],
            },
            ensure_ascii=False,
        ),
    )
    resultat = await _executer(
        temporal_env,
        "extraction_bon_sil",
        BonDemandeInput(id_bon="BON-0002", fichier_scan=SCAN_PDF).model_dump(),
    )
    assert resultat["statut"] == STATUT_QUARANTAINE
    ligne = resultat["ligne_quarantaine"]
    assert ligne["statut"] == STATUT_QUARANTAINE
    assert ligne["champs_illisibles"] == ["prescripteur", "date_demande"]
    assert ligne["patient_nom"] == "Martin"
    assert github_fictif.appels_put == 1
    lignes = parser_csv(github_fictif.contenus_ecrits[0])
    assert len(lignes) == 1
    assert lignes[0]["examens_ou_actes"] == json.dumps(["NFS"], ensure_ascii=False)
    assert github_fictif.contenus_ecrits[0].splitlines()[0] == ENTETE_CSV


async def test_json_invalide_echec_controle(temporal_env, worker, github_fictif, scan_fictif, monkeypatch):
    _branche_llm(monkeypatch, "voici le bon : {patient_nom: Martin}")
    resultat = await _executer(
        temporal_env,
        "extraction_bon_sil",
        BonDemandeInput(id_bon="BON-0003", fichier_scan=SCAN_PDF).model_dump(),
    )
    assert resultat["statut"] == "ECHEC_CONTROLE"
    assert "JSONDecodeError" in resultat["erreur"]
    assert github_fictif.appels_put == 0


async def test_format_non_supporte_arret_propre(temporal_env, worker, github_fictif, monkeypatch):
    resultat = await _executer(
        temporal_env,
        "extraction_bon_sil",
        BonDemandeInput(id_bon="BON-0004", fichier_scan="https://scans.example.org/bon.txt").model_dump(),
    )
    assert resultat["statut"] == "FORMAT_NON_SUPPORTE"
    assert "format_non_supporte" in resultat["erreur"]
    assert github_fictif.appels_get == 0
    assert github_fictif.appels_put == 0


async def test_date_naissance_format_invalide_quarantaine(
    temporal_env, worker, github_fictif, scan_fictif, monkeypatch
):
    _branche_llm(
        monkeypatch,
        json.dumps(
            {
                "patient_nom": "Martin",
                "date_naissance": "15/03/1980",
                "examens_ou_actes": ["NFS"],
                "champs_illisibles": [],
            },
            ensure_ascii=False,
        ),
    )
    resultat = await _executer(
        temporal_env,
        "extraction_bon_sil",
        BonDemandeInput(id_bon="BON-0005", fichier_scan=SCAN_PDF).model_dump(),
    )
    assert resultat["statut"] == STATUT_QUARANTAINE
    assert resultat["ligne_quarantaine"]["champs_illisibles"] == ["date_naissance"]


async def test_date_naissance_impossible_quarantaine(
    temporal_env, worker, github_fictif, scan_fictif, monkeypatch
):
    _branche_llm(
        monkeypatch,
        json.dumps(
            {
                "patient_nom": "Martin",
                "date_naissance": "1980-13-45",
                "examens_ou_actes": ["NFS"],
                "champs_illisibles": [],
            },
            ensure_ascii=False,
        ),
    )
    resultat = await _executer(
        temporal_env,
        "extraction_bon_sil",
        BonDemandeInput(id_bon="BON-0006", fichier_scan=SCAN_PDF).model_dump(),
    )
    assert resultat["statut"] == STATUT_QUARANTAINE
    assert resultat["ligne_quarantaine"]["champs_illisibles"] == ["date_naissance"]


async def test_examens_absents_quarantaine(temporal_env, worker, github_fictif, scan_fictif, monkeypatch):
    _branche_llm(
        monkeypatch,
        json.dumps(
            {
                "patient_nom": "Martin",
                "date_naissance": "1980-03-15",
                "examens_ou_actes": [],
                "champs_illisibles": [],
            },
            ensure_ascii=False,
        ),
    )
    resultat = await _executer(
        temporal_env,
        "extraction_bon_sil",
        BonDemandeInput(id_bon="BON-0007", fichier_scan=SCAN_PDF).model_dump(),
    )
    assert resultat["statut"] == STATUT_QUARANTAINE
    assert resultat["ligne_quarantaine"]["champs_illisibles"] == ["examens_ou_actes"]


async def test_mise_a_jour_quarantaine_sans_doublon(temporal_env, worker, github_fictif, scan_fictif, monkeypatch):
    github_fictif.csv_existant = (
        ENTETE_CSV + "\n"
        "BON-0008;2026-12-01T10:00:00+00:00;https://scans.example.org/bons/BON-0008.pdf;QUARANTAINE;"
        '["prescripteur"];Martin;Claire;1980-03-15;;["NFS"];false\n'
    )
    _branche_llm(
        monkeypatch,
        json.dumps(
            {
                "patient_nom": "Martin",
                "patient_prenom": "Claire",
                "date_naissance": "1980-03-15",
                "prescripteur": "Dr Bernard",
                "date_demande": None,
                "examens_ou_actes": ["NFS", "CRP"],
                "urgent": False,
                "champs_illisibles": ["date_demande"],
            },
            ensure_ascii=False,
        ),
    )
    resultat = await _executer(
        temporal_env,
        "extraction_bon_sil",
        BonDemandeInput(id_bon="BON-0008", fichier_scan=SCAN_PDF).model_dump(),
    )
    assert resultat["statut"] == STATUT_QUARANTAINE
    assert github_fictif.appels_put == 1
    lignes = parser_csv(github_fictif.contenus_ecrits[0])
    assert len(lignes) == 1
    assert lignes[0]["id_bon"] == "BON-0008"
    assert lignes[0]["prescripteur"] == "Dr Bernard"
    assert lignes[0]["examens_ou_actes"] == json.dumps(["NFS", "CRP"], ensure_ascii=False)
    assert lignes[0]["horodatage"].endswith("+00:00") and lignes[0]["horodatage"] != (
        "2026-12-01T10:00:00+00:00"
    )


async def test_finalisation_complete_marque_envoye_sil(temporal_env, worker, github_fictif):
    github_fictif.csv_existant = (
        ENTETE_CSV + "\n"
        "BON-0009;2026-12-01T10:00:00+00:00;https://scans.example.org/bons/BON-0009.pdf;QUARANTAINE;"
        '["patient_nom"];;Claire;1980-03-15;Dr Bernard;2026-12-01;["NFS"];false\n'
    )
    resultat = await _executer(
        temporal_env,
        "finalisation_sil",
        ChampsCorriges(id_bon="BON-0009", patient_nom="Martin").model_dump(),
    )
    assert resultat["statut"] == STATUT_PRET_ENVOI_SIL
    assert resultat["payload_sil"] == {
        "id_bon": "BON-0009",
        "statut_sil": STATUT_PRET_ENVOI_SIL,
        "patient_nom": "Martin",
        "patient_prenom": "Claire",
        "date_naissance": "1980-03-15",
        "prescripteur": "Dr Bernard",
        "date_demande": "2026-12-01",
        "examens_ou_actes": ["NFS"],
        "urgent": False,
    }
    lignes = parser_csv(github_fictif.contenus_ecrits[0])
    assert len(lignes) == 1
    assert lignes[0]["statut"] == STATUT_ENVOYE_SIL
    assert lignes[0]["champs_illisibles"] == "[]"


async def test_finalisation_encore_incomplete(temporal_env, worker, github_fictif):
    github_fictif.csv_existant = (
        ENTETE_CSV + "\n"
        "BON-0010;2026-12-01T10:00:00+00:00;https://scans.example.org/bons/BON-0010.pdf;QUARANTAINE;"
        '["patient_nom","date_demande"];;Claire;1980-03-15;Dr Bernard;;["NFS"];false\n'
    )
    resultat = await _executer(
        temporal_env,
        "finalisation_sil",
        ChampsCorriges(id_bon="BON-0010", date_demande="2026-12-02").model_dump(),
    )
    assert resultat["statut"] == "ENCORE_INCOMPLET"
    assert set(resultat["champs_manquants"]) == {"patient_nom"}
    lignes = parser_csv(github_fictif.contenus_ecrits[0])
    assert lignes[0]["statut"] == STATUT_QUARANTAINE
    assert lignes[0]["date_demande"] == "2026-12-02"


async def test_finalisation_introuvable(temporal_env, worker, github_fictif):
    resultat = await _executer(
        temporal_env,
        "finalisation_sil",
        ChampsCorriges(id_bon="BON-0011", patient_nom="Martin").model_dump(),
    )
    assert resultat["statut"] == "INTROUVABLE"
    assert github_fictif.appels_put == 0


def test_aller_retour_csv_conserve_les_types():
    lignes = [
        {
            "id_bon": "BON-0012",
            "horodatage": "2026-12-01T10:00:00+00:00",
            "fichier_scan": "https://scans.example.org/bons/BON-0012.pdf",
            "statut": STATUT_QUARANTAINE,
            "champs_illisibles": ["prescripteur", "date_demande"],
            "patient_nom": "Martin",
            "patient_prenom": None,
            "date_naissance": "1980-03-15",
            "prescripteur": None,
            "date_demande": None,
            "examens_ou_actes": ["NFS", "Glycémie à jeun"],
            "urgent": False,
        },
        {
            "id_bon": "BON-0013",
            "horodatage": "",
            "fichier_scan": "",
            "statut": STATUT_QUARANTAINE,
            "champs_illisibles": [],
            "patient_nom": "Faure",
            "patient_prenom": "Léo",
            "date_naissance": "1972-11-02",
            "prescripteur": "Dr Petit",
            "date_demande": "2026-12-02",
            "examens_ou_actes": ["Radio thorax"],
            "urgent": True,
        },
    ]
    texte = composer_csv(lignes)
    lus = [quarantaine.defusionner_ligne(ligne) for ligne in parser_csv(texte)]
    assert lus == lignes
