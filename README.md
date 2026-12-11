# bon-demande-sil

Prototype Mistral Workflows : extraction des données d'un bon de demande scanné (JPEG/PNG/PDF)
puis préparation de l'envoi JSON vers le SIL, avec quarantaine CSV pour les champs illisibles ou
manquants. Données de test fictives uniquement.

## Workflows

### `extraction_bon_sil`

Entrée : `{ "id_bon": "BON-0001", "fichier_scan": "https://.../bon.pdf" }` (URL https d'un
JPEG, PNG ou PDF).

1. Contrôle du format ; non supporté -> journalisation et arrêt propre (`FORMAT_NON_SUPPORTE`).
2. OCR du scan (mistral-ocr-latest).
3. Extraction LLM en température 0, JSON strict, prompt système qui n'invente jamais un champ
   incertain (`null`/`[]` + `champs_illisibles`).
4. Validation du JSON ; réponse non exploitable -> échec contrôlé journalisé (`ECHEC_CONTROLE`).
5. Complétude (`champs_illisibles` vide, `patient_nom` présent, `date_naissance` AAAA-MM-JJ
   valide, `examens_ou_actes` non vide) :
   - complet -> payload retourné avec `statut_sil = "PRET_ENVOI_SIL"` ;
   - incomplet -> ligne écrite dans le CSV de quarantaine avec `statut = "QUARANTAINE"`.

### `finalisation_sil`

Entrée : `{ "id_bon": "BON-0002", ...champs corrigés par l'opérateur }` (tous optionnels sauf
`id_bon`). Lit la ligne de quarantaine, applique les corrections, revalide la complétude :
- complète -> CSV marqué `statut = "ENVOYE_SIL"` et payload `PRET_ENVOI_SIL` retourné ;
- encore incomplète -> CSV mis à jour et `ENCORE_INCOMPLET` avec la liste `champs_manquants` ;
- id_bon absent du CSV -> `INTROUVABLE`.

## Quarantaine CSV

`quarantaine_sil.csv` vit dans ce dépôt (branche et chemin configurables), séparateur `;`,
encodage UTF-8, colonnes :
`id_bon;horodatage;fichier_scan;statut;champs_illisibles;patient_nom;patient_prenom;date_naissance;prescripteur;date_demande;examens_ou_actes;urgent`

Mise à jour sans doublon sur `id_bon` ; `examens_ou_actes` et `champs_illisibles` sont des
listes JSON dans leur cellule. L'application externe d'opérateurs lit le fichier en direct
(raw ou API GitHub), fait compléter les champs, puis déclenche `finalisation_sil`.

## Configuration

Variables (voir `.env.example`) :

- `SIL_GITHUB_REPO` : dépôt `owner/name` qui héberge le CSV ;
- `SIL_GITHUB_REF` : branche (défaut `main`) ;
- `SIL_QUARANTAINE_CSV_PATH` : chemin du CSV (défaut `quarantaine_sil.csv`) ;
- `SIL_GITHUB_TOKEN` : PAT fin avec `contents:read/write` sur le dépôt, à définir comme secret
  workspace dans Mistral Studio (jamais dans le dépôt).

## Développement

```bash
uv sync --all-packages
cd apps/worker && uv run --all-packages pytest tests -q
bunx nx run worker:semgrep   # depuis la racine
```

Déploiement : worker des Workflows construit depuis un commit poussé (voir
`deploy/docker/Dockerfile.worker`) ; lancer les workflows par API ou Studio avec les entrées
ci-dessus.

## Application opérateur (quarantaine)

Petite web app locale (`apps/operator`, FastAPI) : elle lit `quarantaine_sil.csv` en direct
(raw GitHub, sans jeton pour un dépôt public), affiche les bons `QUARANTAINE` avec leurs
champs manquants surlignés, et déclenche `finalisation_sil` après correction par l'opérateur.
Le JSON final (`PRET_ENVOI_SIL`) est affiché avec un bouton copier ; le CSV est mis à jour par
le workflow seul (`ENVOYE_SIL`).

Configuration (même `.env` que le worker) : `SIL_GITHUB_REPO`, `SIL_GITHUB_REF`,
`SIL_QUARANTAINE_CSV_PATH`, `DEPLOYMENT_NAME`, `MISTRAL_API_KEY` ; `GITHUB_TOKEN` optionnel
si le dépôt est privé.

```bash
uv sync --all-packages
uv run --all-packages uvicorn app_operator.main:app --host 127.0.0.1 --port 8000
```

Puis ouvrir http://localhost:8000. Écoute locale uniquement, sans authentification :
prototype sur données fictives — ne pas exposer ni y placer de vraies données patient
(le dépôt de quarantaine est public).
