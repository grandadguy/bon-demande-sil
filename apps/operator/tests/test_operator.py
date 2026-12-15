"""Tests de l'application opérateur sur données fictives (GitHub et API Mistral simulés)."""

import json

from fastapi.testclient import TestClient

from app_operator import csv_quarantaine, finalisation, main
from worker.sil.models import STATUT_ENVOYE_SIL, STATUT_QUARANTAINE

ENTETE = (
    "id_bon;horodatage;fichier_scan;statut;champs_illisibles;patient_nom;patient_prenom;"
    "date_naissance;prescripteur;date_demande;examens_ou_actes;urgent"
)

CSV_FICTIF = (
    ENTETE + "\n"
    "BON-0001;2026-12-01T10:00:00+00:00;https://scans.example.org/bons/BON-0001.pdf;QUARANTAINE;"
    '["prescripteur"];Martin;Claire;1980-03-15;;2026-12-01;["NFS"];false\n'
    "BON-0002;2026-12-01T09:00:00+00:00;https://scans.example.org/bons/BON-0002.pdf;"
    + STATUT_ENVOYE_SIL +
    ';[];Faure;Léo;1972-11-02;Dr Petit;2026-12-02;["Radio thorax"];true\n'
    "BON-0003;2026-12-02T08:00:00+00:00;https://scans.example.org/bons/BON-0003.pdf;QUARANTAINE;"
    '[];;;;;;;;\n'
)


def test_construire_vue_filtre_et_calcule_les_manquants():
    vues = csv_quarantaine.construire_vue(CSV_FICTIF)
    assert [vue["id_bon"] for vue in vues] == ["BON-0001", "BON-0003"]
    assert vues[0]["champs_manquants"] == ["prescripteur"]
    assert set(vues[1]["champs_manquants"]) == {"patient_nom", "date_naissance", "examens_ou_actes"}


def test_construire_vue_vide():
    assert csv_quarantaine.construire_vue("") == []


def test_route_quarantaine(monkeypatch):
    async def _lire_csv():
        return CSV_FICTIF

    monkeypatch.setattr(csv_quarantaine, "lire_csv", _lire_csv)
    client = TestClient(main.app)
    reponse = client.get("/api/quarantaine")
    assert reponse.status_code == 200
    corps = reponse.json()
    assert [ligne["id_bon"] for ligne in corps["lignes"]] == ["BON-0001", "BON-0003"]


def test_route_finalise_et_renvoie_le_json(monkeypatch):
    payload = {
        "id_bon": "BON-0001",
        "statut_sil": "PRET_ENVOI_SIL",
        "patient_nom": "Martin",
        "prescripteur": "Dr Bernard",
    }
    reçus = {}

    async def _demarrer(champs):
        reçus["champs"] = champs
        return {"statut_execution": "COMPLETED", "resultat": {"statut": "PRET_ENVOI_SIL", "payload_sil": payload}}

    monkeypatch.setattr(finalisation, "demarrer_finalisation", _demarrer)
    client = TestClient(main.app)
    demande = {"id_bon": "BON-0001", "prescripteur": "Dr Bernard"}
    reponse = client.post("/api/finaliser", json=demande)
    assert reponse.status_code == 200
    assert reponse.json()["resultat"]["payload_sil"] == payload
    assert reçus["champs"].id_bon == "BON-0001"
    assert reçus["champs"].prescripteur == "Dr Bernard"
    assert reçus["champs"].patient_nom is None


def test_route_finalise_erreur_workflow(monkeypatch):
    async def _demarrer(champs):
        raise RuntimeError("MISTRAL_API_KEY n'est pas configurée dans le .env")

    monkeypatch.setattr(finalisation, "demarrer_finalisation", _demarrer)
    client = TestClient(main.app)
    reponse = client.post("/api/finaliser", json={"id_bon": "BON-0009"})
    assert reponse.status_code == 500
    assert "MISTRAL_API_KEY" in reponse.json()["detail"]
