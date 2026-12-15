from typing import Annotated

from env import BaseEnv, WorkspaceSecret


class Env(BaseEnv):
    # GitHub repository holding the quarantaine CSV, as `owner/name`. The workflow refuses to run
    # its quarantaine activities while the repository or the token is unset.
    sil_github_repo: str = ""
    # Branch the workflow reads and writes the CSV on.
    sil_github_ref: str = "main"
    # Path of the CSV inside the repository; the external operator application reads it there.
    sil_quarantaine_csv_path: str = "quarantaine_sil.csv"
    # Fine-grained PAT with contents:read/write on the repository, bound from the workspace secret.
    sil_github_token: Annotated[str | None, WorkspaceSecret()] = None


env = Env()
