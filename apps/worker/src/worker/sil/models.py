"""Structures de données partagées par les workflows extraction_bon_sil et finalisation_sil."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

STATUT_PRET_ENVOI_SIL = "PRET_ENVOI_SIL"
STATUT_QUARANTAINE = "QUARANTAINE"
STATUT_ENVOYE_SIL = "ENVOYE_SIL"

COLONNES_QUARANTAINE = [
    "id_bon",
    "horodatage",
    "fichier_scan",
    "statut",
    "champs_illisibles",
    "patient_nom",
    "patient_prenom",
    "date_naissance",
    "prescripteur",
    "date_demande",
    "examens_ou_actes",
    "examens_codes_nabm",
    "examens_non_codes",
    "urgent",
]

_CHAMPS_TEXTE = (
    "patient_nom",
    "patient_prenom",
    "date_naissance",
    "prescripteur",
    "date_demande",
)


class BonExtrait(BaseModel):
    """Structure JSON attendue du modèle d'extraction (température 0)."""

    model_config = ConfigDict(hide_input_in_errors=True)

    patient_nom: str | None = None
    patient_prenom: str | None = None
    date_naissance: str | None = None
    prescripteur: str | None = None
    date_demande: str | None = None
    examens_ou_actes: list[str] = Field(default_factory=list)
    urgent: bool | None = None
    champs_illisibles: list[str] = Field(default_factory=list)


class BonDemandeInput(BaseModel):
    """Entrée du workflow extraction_bon_sil."""

    model_config = ConfigDict(hide_input_in_errors=True)

    id_bon: str
    # URL https du scan (JPEG, PNG ou PDF) ; le prototype n'accepte que ce format d'entrée.
    fichier_scan: str


class ResultatExtraction(BaseModel):
    """Sortie du workflow extraction_bon_sil.

    `statut` vaut PRET_ENVOI_SIL (bon complet), QUARANTAINE (bon incomplet ou illisible),
    ECHEC_CONTROLE (JSON du modèle non exploitable) ou FORMAT_NON_SUPPORTE.
    """

    model_config = ConfigDict(hide_input_in_errors=True)

    id_bon: str
    statut: str
    payload_sil: dict[str, Any] | None = None
    ligne_quarantaine: dict[str, Any] | None = None
    erreur: str | None = None


class CodeExamen(BaseModel):
    """Un examen/acte et son code NABM validé."""

    model_config = ConfigDict(hide_input_in_errors=True)

    examen: str
    code: str


class ChampsCorriges(BaseModel):
    """Champs complétés ou corrigés par l'opérateur pour un id_bon en quarantaine."""

    model_config = ConfigDict(hide_input_in_errors=True)

    id_bon: str
    patient_nom: str | None = None
    patient_prenom: str | None = None
    date_naissance: str | None = None
    prescripteur: str | None = None
    date_demande: str | None = None
    examens_ou_actes: list[str] | None = None
    examens_codes_nabm: list[CodeExamen] | None = None
    urgent: bool | None = None


class ResultatFinalisation(BaseModel):
    """Sortie du workflow finalisation_sil.

    `statut` vaut PRET_ENVOI_SIL (JSON final prêt), ENCORE_INCOMPLET (champs manquants listés)
    ou INTROUVABLE (aucune ligne de quarantaine pour cet id_bon).
    """

    model_config = ConfigDict(hide_input_in_errors=True)

    id_bon: str
    statut: str
    payload_sil: dict[str, Any] | None = None
    champs_manquants: list[str] = Field(default_factory=list)
    erreur: str | None = None


def champs_manquants_completude(
    *,
    patient_nom: str | None,
    date_naissance: str | None,
    examens_ou_actes: list[str] | None,
    examens_non_codes: list[str] | None = None,
) -> list[str]:
    """Champs exigés par la règle de complétude du bon qui manquent encore.

    `examens_non_codes` non vide ajoute le marqueur `examens_non_codes` : un examen sans code
    NABM rend le bon incomplet, tout comme un champ illisible.
    """
    manquants: list[str] = []
    if not patient_nom:
        manquants.append("patient_nom")
    if not date_naissance:
        manquants.append("date_naissance")
    if not examens_ou_actes:
        manquants.append("examens_ou_actes")
    if examens_non_codes:
        manquants.append("examens_non_codes")
    return manquants


def construire_payload_sil(
    id_bon: str, extrait: BonExtrait, examens_codes_nabm: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    """Payload JSON prêt pour le SIL depuis un extrait complet."""
    return _payload_sil(
        id_bon,
        patient_nom=extrait.patient_nom,
        patient_prenom=extrait.patient_prenom,
        date_naissance=extrait.date_naissance,
        prescripteur=extrait.prescripteur,
        date_demande=extrait.date_demande,
        examens_ou_actes=extrait.examens_ou_actes,
        examens_codes_nabm=examens_codes_nabm or [],
        urgent=extrait.urgent,
    )


def construire_payload_sil_depuis_ligne(id_bon: str, ligne: dict[str, Any]) -> dict[str, Any]:
    """Payload JSON prêt pour le SIL depuis une ligne de quarantaine complétée."""
    return _payload_sil(
        id_bon,
        patient_nom=ligne.get("patient_nom"),
        patient_prenom=ligne.get("patient_prenom"),
        date_naissance=ligne.get("date_naissance"),
        prescripteur=ligne.get("prescripteur"),
        date_demande=ligne.get("date_demande"),
        examens_ou_actes=ligne.get("examens_ou_actes"),
        examens_codes_nabm=ligne.get("examens_codes_nabm") or [],
        urgent=ligne.get("urgent"),
    )


def construire_ligne_quarantaine(
    *,
    id_bon: str,
    horodatage: str,
    fichier_scan: str,
    statut: str,
    champs_illisibles: list[str],
    patient_nom: str | None,
    patient_prenom: str | None,
    date_naissance: str | None,
    prescripteur: str | None,
    date_demande: str | None,
    examens_ou_actes: list[str],
    examens_codes_nabm: list[dict[str, str]] | None = None,
    examens_non_codes: list[str] | None = None,
    urgent: bool | None,
) -> dict[str, Any]:
    """Ligne de quarantaine typée, dans l'ordre des colonnes du CSV."""
    return {
        "id_bon": id_bon,
        "horodatage": horodatage,
        "fichier_scan": fichier_scan,
        "statut": statut,
        "champs_illisibles": champs_illisibles,
        "patient_nom": patient_nom,
        "patient_prenom": patient_prenom,
        "date_naissance": date_naissance,
        "prescripteur": prescripteur,
        "date_demande": date_demande,
        "examens_ou_actes": examens_ou_actes,
        "examens_codes_nabm": examens_codes_nabm or [],
        "examens_non_codes": examens_non_codes or [],
        "urgent": urgent,
    }


def fusionner_champs_corriges(ligne: dict[str, Any], corrections: ChampsCorriges) -> dict[str, Any]:
    """Applique les champs corrigés non nuls d'un opérateur sur une ligne de quarantaine."""
    fusionnee = dict(ligne)
    for champ in _CHAMPS_TEXTE:
        valeur = getattr(corrections, champ)
        if valeur is not None:
            fusionnee[champ] = valeur
    if corrections.examens_ou_actes is not None:
        fusionnee["examens_ou_actes"] = corrections.examens_ou_actes
    if corrections.examens_codes_nabm is not None:
        fusionnee["examens_codes_nabm"] = [
            {"examen": code_examen.examen, "code": code_examen.code}
            for code_examen in corrections.examens_codes_nabm
        ]
    if corrections.urgent is not None:
        fusionnee["urgent"] = corrections.urgent
    return fusionnee


def _payload_sil(id_bon: str, **champs: Any) -> dict[str, Any]:
    return {"id_bon": id_bon, "statut_sil": STATUT_PRET_ENVOI_SIL, **champs}
