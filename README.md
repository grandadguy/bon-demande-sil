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
5. Transcodage NABM de chaque examen (`worker/sil/nabm.py`) :
   1. alias déterministe : recherche dans `donnees/alias_nabm.csv` après normalisation
      (minuscules, sans accents ni ponctuation) — aucune IA, instantané ;
   2. sinon LLM local OpenAI-compatible (Ollama, ex. Qwen3-8B en température 0, JSON strict)
      qui choisit dans la table NABM complète (sans préfiltre) ;
   3. liste blanche : un code hors table est rejeté -> examen non codé ;
   4. LLM injoignable ou examen non codé -> le bon part en quarantaine avec
      `examens_non_codes` (jamais d'échec du workflow).
6. Complétude (`champs_illisibles` vide, `patient_nom` présent, `date_naissance` AAAA-MM-JJ
   valide, `examens_ou_actes` non vide, tous les examens codés) :
   - complet -> payload retourné avec `statut_sil = "PRET_ENVOI_SIL"` et les
     `examens_codes_nabm` (`examen`, `code`, `libelle`) ;
   - incomplet -> ligne écrite dans le CSV de quarantaine avec `statut = "QUARANTAINE"`.

### `finalisation_sil`

Entrée : `{ "id_bon": "BON-0002", ...champs corrigés par l'opérateur }` (tous optionnels sauf
`id_bon`). Lit la ligne de quarantaine, applique les corrections, revalide la complétude
(codes NABM validés contre la table, `examens_non_codes` vides) :
- complète -> CSV marqué `statut = "ENVOYE_SIL"`, payload `PRET_ENVOI_SIL` retourné et
  **enrichissement automatique de l'alias NABM** : les codages LLM validés sont ajoutés à
  `donnees/alias_nabm.csv` (le prochain bon identique sera codé sans appeler le LLM) ;
- encore incomplète -> CSV mis à jour et `ENCORE_INCOMPLET` avec la liste `champs_manquants` ;
- id_bon absent du CSV -> `INTROUVABLE`.

## Quarantaine CSV

`quarantaine_sil.csv` vit dans ce dépôt (branche et chemin configurables), séparateur `;`,
encodage UTF-8, colonnes :
`id_bon;horodatage;fichier_scan;statut;champs_illisibles;patient_nom;patient_prenom;date_naissance;prescripteur;date_demande;examens_ou_actes;examens_codes_nabm;examens_non_codes;urgent`

Mise à jour sans doublon sur `id_bon` ; `champs_illisibles`, `examens_ou_actes`,
`examens_codes_nabm` et `examens_non_codes` sont des listes JSON dans leur cellule.
L'application externe d'opérateurs lit le fichier en direct (raw ou API GitHub), fait
compléter les champs et coder les examens restants, puis déclenche `finalisation_sil`.

## Table et alias NABM

- `donnees/nabm.csv` : table officielle, colonnes `code;libelle` — **à remplacer** par
  l'export officiel ; le dépôt contient `donnees/nabm.example.csv` (codes `B999xx`
  fictifs) pour les tests ;
- `donnees/alias_nabm.csv` : correspondances apprises `alias;code` (ex. `kaliemie;B99902`),
  enrichi automatiquement par `finalisation_sil` et complété à la main si besoin ;
- chemin de la table et de l'alias : `NABM_TABLE_PATH`, `NABM_ALIAS_PATH`.

## Configuration

Variables (voir `.env.example`) :

- `SIL_GITHUB_REPO` : dépôt `owner/name` qui héberge le CSV ;
- `SIL_GITHUB_REF` : branche (défaut `main`) ;
- `SIL_QUARANTAINE_CSV_PATH` : chemin du CSV (défaut `quarantaine_sil.csv`) ;
- `SIL_GITHUB_TOKEN` : PAT fin avec `contents:read/write` sur le dépôt, à définir comme secret
  workspace dans Mistral Studio (jamais dans le dépôt) ;
- `NABM_LLM_URL` : endpoint OpenAI-compatible du LLM de transcodage
  (Ollama local : `http://localhost:11434/v1`) ;
- `NABM_LLM_MODEL` : modèle (ex. `qwen3:8b`, recommandé pour une 3060 Ti 8 Go).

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
