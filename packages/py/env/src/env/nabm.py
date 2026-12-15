from env._base import BaseEnv


class Env(BaseEnv):
    # OpenAI-compatible endpoint of the local transcodage model, e.g. Ollama:
    # http://localhost:11434/v1. The workflow refuses no LLM silently: unset URL or model makes
    # the transcodage activity fail, so the configuration mistake is visible.
    nabm_llm_url: str = ""
    # Model name served at that endpoint (e.g. qwen3:8b).
    nabm_llm_model: str = ""
    # NABM table (code;libelle) read from the worker checkout; the file is committed in the
    # repository, so a managed worker and a self-hosted worker resolve the same relative path.
    nabm_table_path: str = "donnees/nabm.csv"
    # Alias file (alias;code), same repository; finalisation_sil appends learned rows to it
    # through the GitHub Contents API.
    nabm_alias_path: str = "donnees/alias_nabm.csv"


env = Env()
