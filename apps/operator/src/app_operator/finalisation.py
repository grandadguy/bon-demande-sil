"""Démarrage de finalisation_sil depuis l'application opérateur.

Utilise la même clé API et le même nom de déploiement que le worker (``.env`` partagé) :
déploiement managé ou worker auto-hébergé, l'app ne change pas.
"""

from typing import Any

from worker.sil.models import ChampsCorriges


async def demarrer_finalisation(champs: ChampsCorriges) -> dict[str, Any]:
    from env.mistral import env as mistral_env
    from env.workflows import env as workflows_env
    from mistralai.client import Mistral

    if not mistral_env.mistral_api_key:
        raise RuntimeError("MISTRAL_API_KEY n'est pas configurée dans le .env")
    client = Mistral(api_key=mistral_env.mistral_api_key)
    response = await client.workflows.execute_workflow_async(
        workflow_identifier="finalisation_sil",
        input=champs.model_dump(exclude_none=True),
        deployment_name=workflows_env.deployment_name or None,
        wait_for_result=True,
        timeout_seconds=120,
    )
    return {"statut_execution": response.status, "resultat": response.result}
