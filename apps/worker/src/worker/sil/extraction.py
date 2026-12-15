"""Activités d'extraction : OCR du scan, appel LLM en température 0, journalisation des échecs.

Les appels réseau passent par le plugin Mistral des Workflows ; les imports du client brut
(`mistralai.client.models`) restent dans les activités qui les utilisent.
"""

from datetime import timedelta

import mistralai.workflows as workflows
import structlog
from mistralai.workflows.plugins.mistralai import (
    ChatCompletionRequest,
    SystemMessage,
    UserMessage,
    mistralai_chat_complete,
    mistralai_ocr,
)

logger = structlog.get_logger(__name__)

MODELE_OCR = "mistral-ocr-latest"
MODELE_EXTRACTION = "mistral-small-latest"
TEMPERATURE_EXTRACTION = 0.0

SYSTEM_PROMPT_EXTRACTION = (
    "Tu es un assistant d'extraction documentaire strict. N'invente jamais une information "
    "absente, coupée, floue, raturée ou ambiguë. Si une information n'est pas visible ou n'est "
    "pas lisible avec certitude, mets null (ou [] pour une liste) et ajoute le nom exact du champ "
    "dans 'champs_illisibles'. Ne retiens que les examens/actes clairement cochés ou lisibles, "
    "jamais les lignes barrées. Réponds uniquement avec un JSON valide respectant exactement les "
    "clés demandées, sans texte autour ni balises Markdown."
)


@workflows.activity(
    name="sil-ocr_scan",
    start_to_close_timeout=timedelta(seconds=120),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
)
async def ocr_scan(fichier_scan: str) -> str:
    """Extrait le texte du scan (JPEG, PNG ou PDF) avec Mistral OCR."""
    from mistralai.client.models import DocumentURLChunk
    from mistralai.workflows.plugins.mistralai import OCRRequest

    resultat = await mistralai_ocr(
        OCRRequest(
            model=MODELE_OCR,
            document=DocumentURLChunk(document_url=fichier_scan),
        )
    )
    return "\n\n".join(page.markdown for page in resultat.pages)


@workflows.activity(
    name="sil-extraire_champs_llm",
    start_to_close_timeout=timedelta(seconds=120),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
)
async def extraire_champs_llm(texte_ocr: str) -> str:
    """Appelle le modèle d'extraction en température 0, JSON strict, et renvoie la réponse brute.

    La réponse reste une chaîne : le workflow la parse lui-même pour distinguer un JSON invalide
    (échec contrôlé avec journalisation) d'un bon incomplet (quarantaine).
    """
    from mistralai.client.models import ResponseFormat

    request = ChatCompletionRequest(
        model=MODELE_EXTRACTION,
        temperature=TEMPERATURE_EXTRACTION,
        response_format=ResponseFormat(type="json_object"),
        messages=[
            SystemMessage(content=SYSTEM_PROMPT_EXTRACTION),
            UserMessage(content="Extrais les données de ce bon de demande scanné :\n\n" + texte_ocr),
        ],
    )
    resultat = await mistralai_chat_complete(request)
    return resultat.choices[0].message.content or ""


@workflows.activity(name="sil-journaliser_echec", retry_policy_max_attempts=1)
async def journaliser_echec(id_bon: str, erreur: str, reponse_brute: str | None = None) -> None:
    """Journalise un échec contrôlé (id_bon, erreur, réponse brute) côté worker."""
    logger.error("extraction_bon_echec_controle", id_bon=id_bon, erreur=erreur, reponse_brute=reponse_brute)
