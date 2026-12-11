"""finalisation_sil : champs corrigés d'un id_bon en quarantaine -> JSON final pour le SIL.

Lit la ligne de quarantaine de l'id_bon, applique les champs corrigés par l'opérateur, revalide
la complétude : complète -> CSV marqué ENVOYE_SIL et payload PRET_ENVOI_SIL retourné ; encore
incomplète -> CSV mis à jour avec les champs corrigés et liste des champs manquants retournée.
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
from worker.sil.quarantaine import lire_ligne_quarantaine, maj_ligne_quarantaine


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
        manquants = champs_manquants_completude(
            patient_nom=fusionnee.get("patient_nom"),
            date_naissance=fusionnee.get("date_naissance"),
            examens_ou_actes=fusionnee.get("examens_ou_actes"),
        )
        if manquants:
            fusionnee["statut"] = STATUT_QUARANTAINE
            fusionnee["champs_illisibles"] = manquants
            await maj_ligne_quarantaine(fusionnee)
            return ResultatFinalisation(
                id_bon=data.id_bon,
                statut="ENCORE_INCOMPLET",
                champs_manquants=manquants,
            )

        fusionnee["statut"] = STATUT_ENVOYE_SIL
        fusionnee["champs_illisibles"] = []
        await maj_ligne_quarantaine(fusionnee)
        payload = construire_payload_sil_depuis_ligne(data.id_bon, fusionnee)
        return ResultatFinalisation(id_bon=data.id_bon, statut=STATUT_PRET_ENVOI_SIL, payload_sil=payload)
