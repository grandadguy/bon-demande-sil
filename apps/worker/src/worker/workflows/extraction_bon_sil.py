"""extraction_bon_sil : scan d'un bon de demande -> payload SIL ou ligne de quarantaine CSV.

Contrôle du format, OCR, extraction LLM en température 0 (JSON strict, aucun champ inventé),
validation et aiguillage : bon complet -> payload PRET_ENVOI_SIL ; bon incomplet ou illisible ->
quarantaine CSV sans doublon sur id_bon ; JSON du modèle non exploitable -> échec contrôlé
journalisé ; format non supporté -> arrêt propre journalisé.
"""

import json
import re
from datetime import date

import mistralai.workflows as workflows
from pydantic import ValidationError

from worker.sil.extraction import extraire_champs_llm, journaliser_echec, ocr_scan
from worker.sil.models import (
    STATUT_PRET_ENVOI_SIL,
    STATUT_QUARANTAINE,
    BonDemandeInput,
    BonExtrait,
    ResultatExtraction,
    champs_manquants_completude,
    construire_ligne_quarantaine,
    construire_payload_sil,
)
from worker.sil.nabm import coder_examens_nabm
from worker.sil.quarantaine import maj_ligne_quarantaine

FORMATS_SUPPORTES = (".jpg", ".jpeg", ".png", ".pdf")
_FORMAT_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _format_supporte(fichier_scan: str) -> bool:
    chemin = fichier_scan.split("?", 1)[0].split("#", 1)[0].lower()
    return chemin.startswith("https://") and chemin.endswith(FORMATS_SUPPORTES)


def _date_naissance_valide(valeur: str | None) -> bool:
    if valeur is None or _FORMAT_DATE.match(valeur) is None:
        return False
    try:
        date.fromisoformat(valeur)
    except ValueError:
        return False
    return True


def _parser_extrait(reponse_brute: str) -> BonExtrait:
    return BonExtrait.model_validate(json.loads(reponse_brute))


@workflows.workflow.define(name="extraction_bon_sil")
class ExtractionBonSil:
    @workflows.workflow.entrypoint
    async def run(self, data: BonDemandeInput) -> ResultatExtraction:
        if not _format_supporte(data.fichier_scan):
            erreur = "format_non_supporte: le scan doit être une URL https vers un fichier JPEG, PNG ou PDF"
            await journaliser_echec(id_bon=data.id_bon, erreur=erreur)
            return ResultatExtraction(id_bon=data.id_bon, statut="FORMAT_NON_SUPPORTE", erreur=erreur)

        texte_ocr = await ocr_scan(data.fichier_scan)
        reponse_brute = await extraire_champs_llm(texte_ocr)

        try:
            extrait = _parser_extrait(reponse_brute)
        except (json.JSONDecodeError, ValidationError) as erreur:
            message = f"{type(erreur).__name__}: {erreur}"
            await journaliser_echec(id_bon=data.id_bon, erreur=message, reponse_brute=reponse_brute)
            return ResultatExtraction(id_bon=data.id_bon, statut="ECHEC_CONTROLE", erreur=message)

        codages: list[dict[str, str]] = []
        examens_non_codes: list[str] = []
        if extrait.examens_ou_actes:
            transcodage = await coder_examens_nabm(extrait.examens_ou_actes)
            codages = transcodage["codages"]
            examens_non_codes = transcodage["non_codes"]

        manquants = list(
            dict.fromkeys(
                extrait.champs_illisibles
                + champs_manquants_completude(
                    patient_nom=extrait.patient_nom,
                    date_naissance=(
                        extrait.date_naissance if _date_naissance_valide(extrait.date_naissance) else None
                    ),
                    examens_ou_actes=extrait.examens_ou_actes,
                    examens_non_codes=examens_non_codes,
                )
            )
        )
        if not manquants:
            payload = construire_payload_sil(data.id_bon, extrait, codages)
            return ResultatExtraction(id_bon=data.id_bon, statut=STATUT_PRET_ENVOI_SIL, payload_sil=payload)

        ligne = construire_ligne_quarantaine(
            id_bon=data.id_bon,
            horodatage=workflows.workflow.now().isoformat(),
            fichier_scan=data.fichier_scan,
            statut=STATUT_QUARANTAINE,
            champs_illisibles=manquants,
            patient_nom=extrait.patient_nom,
            patient_prenom=extrait.patient_prenom,
            date_naissance=extrait.date_naissance,
            prescripteur=extrait.prescripteur,
            date_demande=extrait.date_demande,
            examens_ou_actes=extrait.examens_ou_actes,
            examens_codes_nabm=codages,
            examens_non_codes=examens_non_codes,
            urgent=extrait.urgent,
        )
        ligne_ecrite = await maj_ligne_quarantaine(ligne)
        return ResultatExtraction(
            id_bon=data.id_bon,
            statut=STATUT_QUARANTAINE,
            ligne_quarantaine=ligne_ecrite,
        )
