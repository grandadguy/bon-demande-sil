"""finalisation_sil : champs corrigés d'un id_bon en quarantaine -> JSON final pour le SIL.

Lit la ligne de quarantaine de l'id_bon, applique les champs corrigés par l'opérateur (codes
NABM compris), revalide la complétude et l'appartenance des codes à la table : complète ->
CSV marqué ENVOYE_SIL, alias NABM enrichi des correspondances apprises, payload
PRET_ENVOI_SIL retourné ; encore incomplète -> CSV mis à jour et champs manquants listés.
"""

import mistralai.workflows as workflows

from worker.sil.models import (
    STATUT_ENVOYE_SIL,
    STATUT_PRET_ENVOI_SIL,
    STATUT_QUARANTAINE,
    ChampsCorriges,
    ResultatFinalisation,
    champs_manquants_completude,
    construire_payload_sil_depuis_ligne,
    fusionner_champs_corriges,
)
from worker.sil.nabm import enrichir_alias_nabm, normaliser, valider_codes_nabm
from worker.sil.quarantaine import lire_ligne_quarantaine, maj_ligne_quarantaine


def _examens_sans_code(examens: list[str] | None, codages: list[dict[str, str]] | None) -> list[str]:
    codes_par_examen = {normaliser(codage.get("examen", "")) for codage in (codages or [])}
    return [
        examen
        for examen in (examens or [])
        if normaliser(examen) not in codes_par_examen
    ]


@workflows.workflow.define(name="finalisation_sil")
class FinalisationSil:
    @workflows.workflow.entrypoint
    async def run(self, data: ChampsCorriges) -> ResultatFinalisation:
        ligne = await lire_ligne_quarantaine(data.id_bon)
        if ligne is None:
            return ResultatFinalisation(
                id_bon=data.id_bon,
                statut="INTROUVABLE",
                erreur=f"aucune ligne de quarantaine pour id_bon={data.id_bon}",
            )

        fusionnee = fusionner_champs_corriges(ligne, data)
        codages = fusionnee.get("examens_codes_nabm") or []
        codes_refuses = await valider_codes_nabm(codages)
        if codes_refuses:
            codages = [codage for codage in codages if codage.get("code") not in codes_refuses]
            fusionnee["examens_codes_nabm"] = codages

        examens_non_codes = _examens_sans_code(fusionnee.get("examens_ou_actes"), codages)
        manquants = champs_manquants_completude(
            patient_nom=fusionnee.get("patient_nom"),
            date_naissance=fusionnee.get("date_naissance"),
            examens_ou_actes=fusionnee.get("examens_ou_actes"),
            examens_non_codes=examens_non_codes,
        )
        if manquants or examens_non_codes:
            fusionnee["statut"] = STATUT_QUARANTAINE
            fusionnee["champs_illisibles"] = manquants
            fusionnee["examens_non_codes"] = examens_non_codes
            await maj_ligne_quarantaine(fusionnee)
            return ResultatFinalisation(
                id_bon=data.id_bon,
                statut="ENCORE_INCOMPLET",
                champs_manquants=list(dict.fromkeys(manquants + examens_non_codes)),
            )

        fusionnee["statut"] = STATUT_ENVOYE_SIL
        fusionnee["champs_illisibles"] = []
        fusionnee["examens_non_codes"] = []
        await maj_ligne_quarantaine(fusionnee)
        await enrichir_alias_nabm(codages)
        payload = construire_payload_sil_depuis_ligne(data.id_bon, fusionnee)
        return ResultatFinalisation(id_bon=data.id_bon, statut=STATUT_PRET_ENVOI_SIL, payload_sil=payload)
