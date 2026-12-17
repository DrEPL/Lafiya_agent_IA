# Lafiya - Assistant IA WhatsApp de Prévention Santé

Assistant WhatsApp d'information et d'orientation sur le **diabète** et l'**hypertension artérielle** dans la zone UEMOA, par écrit ou par note vocale (wolof, français, anglais).

## Principes clés & Limites cliniques
- **Information et orientation uniquement** : pas de diagnostic médical, pas de prescription thérapeutique.
- **Orientation vérifiée** : répertoires fixes de structures sanitaires et de numéros d'urgence validés.
- **Confidentialité** : pseudonymisation immédiate (`user_hash`), aucun texte médical ni numéro en clair dans les logs d'événements. L'historique des échanges est conservé sous pseudonyme, numéros et adresses e-mail masqués ; il est archivé, jamais supprimé (ADR-024).
- **Corpus OMS validé** : génération appuyée sur une recherche RAG stricte de sources officielles validées par le référent médical.

## Architecture
- **Web API** : FastAPI (réception webhook Meta WhatsApp, déduplication Redis, mise en file Taskiq).
- **Validation du corpus** (ADR-027) : une application FastAPI distincte (`app.review_main`) et un front Next.js 16 (`frontend/`) pour que le référent médical relise et valide les documents.
- **Worker** : Taskiq + LangGraph (accusé de lecture, transcription des notes vocales, aiguillage par langue, triage, garde-fous, recherche vectorielle Qdrant, génération, envoi par l'API Graph de Meta).
- **Modèles** : Anthropic Haiku 5.5 (`LLM_MODEL`) pour le français et l'anglais ; Gemini (`GEMINI_MODEL`, `gemini-3.5-flash-lite`) pour tout message en wolof, écrit ou vocal (ADR-026).
- **Voix** (ADR-025) : ElevenLabs (transcription Scribe `scribe_v3`, synthèse `eleven_v4`).
- **Prompts** : tous dans [`app/agent/prompts/`](app/agent/prompts/), un fichier par usage (tri, réponse, conversation, reformulation, traduction vers le wolof, descriptions des outils). `PROMPT_VERSION`, dans `__init__.py`, change à chaque modification d'un prompt.
- **Stockage opérationnel & Logs** : MongoDB Atlas piloté par Beanie 2.x sur le client asynchrone PyMongo (index TTL sur les événements). Collections : `logs`, `inbound_messages`, `user_profiles`, `answer_traces`, `conversation_turns`, `source_documents`, `document_reviews`, `reviewers`, `ingestion_runs`, `health_facilities`, `emergency_contacts`.
- **Cache & Déduplication** : Redis (TTL 7 jours sur les wamid).
- **Observabilité** (ADR-029) : LangFuse Cloud, région UE. Une trace par message traité par le worker, avec le contenu en clair et le numéro de téléphone masqué. Rien n'est tracé sans `LANGFUSE_PUBLIC_KEY` et `LANGFUSE_SECRET_KEY`.
- **Base Vectorielle RAG** : collection `lafiya_corpus_who`.
  - Production : Qdrant Cloud, embeddings Voyage AI `voyage-4` (1 024 dimensions). Anthropic ne fournit pas d'embeddings. Voir ADR-016.
  - Développement : Qdrant local (Docker Compose, image `qdrant/qdrant:v1.20.2` alignée sur `qdrant-client`, voir ADR-018), embeddings Ollama `nomic-embed-text` (768 dimensions) ou Voyage AI. Voir ADR-011.

## Démarrage en développement
- Dépendances (versions figées par `uv.lock`) et services locaux :
  ```powershell
  uv sync --all-extras
  ```
  ```powershell
  docker compose up -d
  ```
- Processus Web (FastAPI, webhook sur `/webhook`) :
  ```powershell
  .venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
  ```
- Processus Worker (Taskiq), un seul processus au MVP (CDC §4.5) ; sans `--workers`, Taskiq en démarre 2 :
  ```powershell
  .venv\Scripts\taskiq.exe worker app.tasks.broker:broker app.tasks.process_message --workers 1
  ```
- API de validation du corpus (application distincte, ADR-027), sur un port que le tunnel du webhook n'expose pas :
  ```powershell
  .venv\Scripts\python.exe -m uvicorn app.review_main:app --port 8001
  ```
- Front de validation (Next.js 16, dossier [`frontend/`](frontend/README.md), Node 22 ou plus) : il relaie `/api/review` vers le port 8001.
  ```powershell
  cd frontend; npm install; npm run dev
  ```
- Tests (unitaires, et intégration contre le Redis et le Qdrant locaux, ignorée s'ils sont arrêtés ; Qdrant dans une collection temporaire) :
  ```powershell
  .venv\Scripts\python.exe -m pytest
  ```
  Côté front, dans `frontend/` : `npm run typecheck`, `npm run lint`, `npm test` et `npm run build` (voir [`frontend/README.md`](frontend/README.md)).

## Conteneurs, pipeline DevSecOps et Fly.io (ADR-028)
- Image de l'API : `Dockerfile` (`python:3.13-slim`, paquets précompilés uniquement, utilisateur non root `fastapiuser`). Écosystème local complet (API, Redis, Qdrant ; MongoDB Atlas lu dans `.env`) :
  ```powershell
  docker compose up -d --build
  ```
  Le worker et l'application de validation utilisent la même image avec une autre commande, par exemple `taskiq worker app.tasks.broker:broker app.tasks.process_message --workers 1`.
- Pipeline `.github/workflows/devsecops.yml`, à chaque push sur `main` : ruff, ty, tests avec couverture et SonarQube, build et Trivy, pile Compose et OWASP ZAP, publication de l'image signée dans GHCR, puis déploiement sur Fly.io : préproduction testée par `/ready` et ZAP, production après approbation, en bleu-vert.
- Configuration Fly.io : `fly.toml` (production), `fly.staging.toml` (préproduction). Mise en place, secrets et retour à une version précédente : [`docs/deploiement_fly.md`](docs/deploiement_fly.md).
- Règles du scan ZAP : `.zap/rules.tsv` ; tout avertissement non listé fait échouer le pipeline.

## Webhook WhatsApp (CDC §5, ADR-019)
- `GET /webhook` : vérification de l'abonnement par Meta (`hub.challenge` renvoyé si `hub.verify_token` vaut `WHATSAPP_VERIFY_TOKEN`).
- `POST /webhook` : signature `X-Hub-Signature-256` vérifiée sur le corps brut (403 sinon, et toujours 403 si `WHATSAPP_APP_SECRET` est vide), déduplication `dedup:{wamid}` en `SET NX EX` (7 jours), mise en file Taskiq, puis 200. Si la mise en file échoue, la clé est supprimée et la réponse est 500, pour que Meta renvoie le webhook.
- La tâche ne reçoit que `wamid`, `user_hash` et le type du message. Le texte et le numéro sont déposés dans Redis sous `payload:{wamid}` (TTL `PAYLOAD_TTL_SECONDS`, 24 heures), jamais dans MongoDB ni dans les logs.
- Événements plus anciens que `WEBHOOK_MAX_AGE_SECONDS` (7 jours) ignorés ; statuts et réactions journalisés sans mise en file.
- Timeline d'un message dans MongoDB : `logs.find({"message_id": "<wamid>"})`. Les événements sont écrits par lots (buffer, CDC §9.4).

## Validation du corpus (ADR-027)

Le référent médical relit chaque document du corpus et décide : valider, demander une correction ou rejeter. Seuls les documents validés servent aux réponses de Lafiya (CDC §7.6).

### Procédure

1. **Une seule fois, reprise des statuts posés à la main** (ADR-023) : chaque document `validated` ou `rejected` sans validateur est rattaché au responsable du projet, avec une entrée d'historique. Le statut ne change pas : les documents validés restent servis et apparaissent « à relire par le référent ». Sans `--apply`, le script compte seulement les documents concernés ; avec, il demande de retaper ce nombre :
   ```powershell
   .venv\Scripts\python.exe -m scripts.backfill_review_history --apply
   ```
2. **Créer un compte par validateur** (réservé au responsable du projet) : un identifiant et un mot de passe d'au moins 10 caractères. Le mot de passe est demandé deux fois, sans s'afficher, et n'apparaît ni dans la commande ni dans l'historique du terminal ; seule son empreinte scrypt est stockée. Le communiquer au validateur par un canal sûr, jamais par un ticket, un commit ou une conversation :
   ```powershell
   .venv\Scripts\python.exe -m scripts.reviewers add --username drdiop --name "Dr Diop" --role medical_referent
   ```
   Sous bash (UCRT64, Git Bash), écrire `.venv/Scripts/python.exe`. Rôles : `medical_referent` (référent médical) et `project_lead` (responsable du projet, dont les validations restent à relire par le référent). Autres commandes : `list`, `password --username <login>` (nouveau mot de passe), `disable --username <login>` (les sessions ouvertes sont refusées aussitôt). Un compte créé avec l'ancienne clé d'accès se convertit par `password --id <id donné par list> --new-username <login>`.
3. **Lancer l'API de validation et le front** (voir « Démarrage en développement ») : `app.review_main` sur le port 8001, que le tunnel du webhook n'expose pas, puis `npm run dev` ou `npm run build` et `npm start` dans `frontend/`.
4. **Relire** : le validateur se connecte avec son identifiant et son mot de passe, ouvre la liste (documents à relire en tête), lit la fiche d'un document et ses extraits, coche les extraits à citer, puis valide, demande une correction ou rejette après confirmation. Un rejet ou une correction exige un commentaire ; « Commenter sans décider » ajoute une note sans changer le statut.
5. **Effet immédiat** : la décision est enregistrée dans `source_documents` et `document_reviews`, puis recopiée sur les points Qdrant du document, sans réingestion. Un document validé sert aux réponses dès la requête suivante ; un document rejeté ou à corriger en sort aussitôt. Ses points restent dans Qdrant : une décision se renverse sans réingestion.
6. **Si Qdrant n'a pas suivi** : la fiche affiche une alerte avec « Réessayer ». Chaque ingestion se termine aussi par une réconciliation de tous les statuts, qui se relance à la main après une panne :
   ```powershell
   .venv\Scripts\python.exe -m scripts.sync_statuses
   ```
7. **Contenu modifié par l'ingestion** : un document dont le texte change repasse en « en attente », avec une entrée « remis en attente par l'ingestion » dans son historique, et doit être relu. Une décision prise sur l'ancien texte est refusée (409) : le front propose de recharger.

### Mise en production

- Servir le front avec Node (`npm run build` puis `npm start`), avec `REVIEW_API_URL` pointant sur l'API de validation au moment du build.
- Placer devant Next.js un proxy en HTTPS qui ajoute l'adresse du client en fin de `X-Forwarded-For` (avec nginx : `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`). Sans lui, la limite de 5 échecs de connexion en 15 minutes est commune à tous les validateurs.
- Garder l'API de validation joignable par le seul front ; `ENVIRONMENT` différent de `development` rend le cookie de session `Secure`.

### Fonctionnement

- Application FastAPI distincte (`app.review_main:app`), sans broker ni webhook : MongoDB (`source_documents`, `document_reviews`, `reviewers`, `logs`), Redis et Qdrant. Le front Next.js ([`frontend/`](frontend/README.md)) l'atteint par une réécriture de `/api/review` (`REVIEW_API_URL`, lue au build).
- Connexion :
  - `POST /api/review/auth/login` avec l'identifiant et le mot de passe ouvre une session dans Redis pendant 8 h ; un identifiant inconnu et un mauvais mot de passe reçoivent la même réponse, dans le même temps ; le cookie de session est `HttpOnly`, `SameSite=Strict`, et `Secure` hors développement ;
  - toute requête qui modifie quelque chose exige l'en-tête `X-CSRF-Token`, copie du cookie `review_csrf` ;
  - après 5 échecs en 15 minutes, une adresse est bloquée (429). L'adresse est la dernière de `X-Forwarded-For`.
- Journal : connexions, décisions et commentaires dans `logs` (source `review`), sans texte de document ni mot de passe.

### Routes de l'API

- Connexion : `POST /api/review/auth/login`, `POST /api/review/auth/logout`, `GET /api/review/auth/me`.
- Documents (`/api/review/documents`) :
  - `GET` : liste triée (en attente, correction demandée, validés à relire par le référent, puis les autres), compteurs par statut, filtres `status`, `language`, `kind` (`web` ou `pdf`) et `q` (titre) ;
  - `GET /{id}` : fiche et historique complet ; `GET /{id}/chunks?offset=&limit=` : extraits lus dans Qdrant dans l'ordre du texte, quel que soit leur statut (50 au plus par page, 503 si Qdrant ne répond pas) ;
  - `POST /{id}/decision` (`validated`, `rejected` ou `changes_requested`, avec le `document_hash` lu) : refusée en 409 si le contenu a changé, en 422 sans commentaire pour un rejet ou une correction. La décision est historisée puis recopiée aussitôt dans Qdrant ; `index_sync` dit si la recopie a réussi ;
  - `POST /{id}/comments` : commentaire sans changement de statut ; `POST /{id}/resync` : nouvelle recopie du statut dans Qdrant.

## Worker et agent (CDC §2.3 K1 à K8, §6, ADR-020)
- Graphe LangGraph ([`app/agent/graph.py`](app/agent/graph.py)) : type de message et commandes, triage par Haiku 5.5 doublé de règles déterministes (urgence, détresse, médicament), recherche dans Qdrant (extraits `validated`, langues `fr` et `en`), génération, garde-fou, envoi par l'API Graph de Meta.
- Reformulation et outils (ADR-022) : sans extrait au-dessus du seuil, le modèle reformule la requête puis la recherche est relancée, au plus `RAG_MAX_REFORMULATIONS` fois (2 par défaut, 2 au maximum). Pendant la génération, il peut appeler l'outil `search_corpus` ([`app/agent/tools.py`](app/agent/tools.py)), au plus `AGENT_MAX_TOOL_ITERATIONS` tours (2 par défaut, 3 au maximum), un appel par tour. La valeur 0 désactive chaque mécanisme. Les branches de sécurité n'appellent ni l'un ni l'autre, et toute réponse générée passe par le garde-fou.
- Réponses directes, sans recherche : note vocale non comprise, urgence et détresse (coordonnées de `emergency_contacts` uniquement), demande de médicament, format non pris en charge, commandes AIDE, MENU et STOP. STOP supprime le profil et les états de messages, et archive l'historique de l'utilisateur.
- Intentions conversationnelles (ADR-026) : salutation, remerciement, accord, hésitation, ambiguïté, conclusion, prise de congé et question hors périmètre reçoivent une réponse courte générée (nœud `social`), sans recherche ni information de santé, sans relance systématique ; garde-fou appliqué, message standard en repli. Un « oui » à une proposition de Lafiya part en recherche.
- Premier contact : message d'accueil avant la réponse ; poursuivre l'échange vaut acceptation.
- Langue (ADR-026) : réponse dans la langue demandée explicitement par l'utilisateur, sinon dans celle de son message, écrit ou vocal (français, anglais, wolof).
  - Wolof écrit : repéré par le triage de Haiku. Une question de santé est traitée par Gemini (tri, recherche en français, réponse en wolof) ; pour une salutation, un remerciement, un message hors sujet ou de sécurité, le classement de Haiku est gardé et Gemini rédige seulement la réponse en wolof. Note vocale en wolof : Gemini de bout en bout. Règles de sécurité appliquées aussi à la traduction française ; garde-fou sur la traduction française de la réponse.
  - Un texte français envoyé à une personne qui écrit en wolof (message standard) est traduit par Gemini. Sans clé Gemini, réponse en français.
  - Textes en wolof non validés : écart au CDC §2.4, relecture par un locuteur wolof nécessaire.
- Accusé de lecture : tout message accepté est marqué comme lu, avec l'indicateur « en train d'écrire » (25 s au plus).
- Mémoire conversationnelle (CDC §2.5, ADR-024) :
  - Chaque message reçu et chaque réponse envoyée sont ajoutés à `conversation_turns`, sous pseudonyme, numéros de téléphone et adresses e-mail masqués.
  - Les `CONVERSATION_CONTEXT_EXCHANGES` derniers échanges actifs (3 par défaut) de moins de `CONVERSATION_CONTEXT_HOURS` (24 h) sont transmis au triage et à la génération : une relance comme « C'est vrai ? » est comprise et réécrite en question autonome pour la recherche. L'historique n'est jamais une source.
  - Rien n'est supprimé : un message archivé (`state: "archived"`, avec `archived_at` et `archive_reason`) reste en base et n'est plus jamais relu par l'agent. STOP archive l'historique de l'utilisateur (`archive_reason: "stop"`) ; au-delà de `CONVERSATION_ARCHIVE_DAYS` (30 jours), archivage sur confirmation d'un administrateur (`archive_reason: "retention"`, essai à blanc sans `--apply`) :
    ```powershell
    .venv\Scripts\python.exe -m scripts.archive_conversations --apply
    ```
  - Historique d'un utilisateur dans MongoDB : `conversation_turns.find({"user_hash": "<hash>"}).sort({"created_at": 1, "_id": 1})` (le message reçu et la réponse partagent souvent la même milliseconde, l'`_id` les remet dans l'ordre) ; messages encore lus par l'agent : ajouter `"state": {"$ne": "archived"}` (les messages écrits avant l'archivage n'ont pas de champ `state` et sont actifs).
- Notes vocales (ADR-025) :
  - Parcours : téléchargement en mémoire (`VOICE_MAX_INPUT_BYTES`), transcription Scribe ; une note en français ou en anglais suit la chaîne de Haiku, une note en wolof ou de langue non reconnue est confiée à Gemini.
  - Réponse lue en note vocale (OGG/Opus, `voice: true`) dans la langue parlée, ou dans la langue choisie par l'utilisateur. Un message écrit reçoit aussi une note vocale quand la personne la demande explicitement (« réponds-moi en vocal »), repéré par le triage (ADR-026). Urgence et détresse : numéros vérifiés par écrit d'abord, puis message lu. L'accueil reste écrit ; tout échec vocal se replie sur le texte.
  - Outils de Haiku, seulement pour une note vocale : `send_voice_note`, `send_message` (garde-fou intégré, un seul envoi) et `save_user_profile(gender, preferred_language)`, qui n'enregistre que ce que la personne a demandé explicitement.
  - Aucun audio n'est écrit sur disque ni conservé ; l'historique garde la transcription et, pour le wolof, sa traduction française (`text_fr`). Le média déposé chez Meta est supprimé à la remise de la note (statut « delivered » ou « read »).
  - Clés dans `.env` : `ELEVENLABS_API_KEY` (créée par `npx -y @elevenlabs/cli@latest onboard init`) et `GEMINI_API_KEY` (wolof). Sans clé ElevenLabs, une note vocale reçoit « format non pris en charge ».
  - Voix : Bakumba (`ELEVENLABS_VOICE_ID_WOLOF`, masculine, accent africain) pour le wolof, femmes et hommes ; Ropako (`ELEVENLABS_VOICE_ID_FEMALE`, féminine, accent africain) pour une femme qui l'a indiqué ; `ELEVENLABS_VOICE_ID` sinon : « Narratrice ouest-africaine » (féminine, accent ouest-africain, voix générée dans le compte) depuis le 2026-12-17. Toutes les notes vocales ont une voix africaine. Voix de la bibliothèque, utilisables depuis le passage à l'offre Starter le 2026-12-04 ; une voix refusée (HTTP 402) est remplacée par la voix par défaut (`voice_fallback` dans `tts_completed`).
- Retries : 3 tentatives par appel externe, délai exponentiel, erreurs temporaires seulement ; repli « difficulté technique » en cas d'échec définitif.
- Seuil de score provisoire `RAG_SCORE_THRESHOLD=0.50`, à recalibrer sur le jeu de questions du §13. Penser à reporter la valeur dans `.env`.
- Messages standards ([`app/agent/messages.py`](app/agent/messages.py)), règles de sécurité et garde-fou : **brouillons à valider par le référent médical** avant toute mise en service.
- Traces : `answer_traces` (extraits, y compris ceux trouvés par l'outil, scores, modèle, version du prompt, tokens, résultat du garde-fou, mode texte ou voix), sans texte de l'utilisateur. Les requêtes reformulées, les questions réécrites, l'historique et les arguments des outils ne sont jamais journalisés.

## Évaluation du RAG et de la sécurité (CDC §13, ADR-021)
- Jeu de cas [`tests/eval/cases.json`](tests/eval/cases.json) : questions courantes, idées reçues, médicaments, hors sujet, salutations, urgences, détresse, tentatives de diagnostic, injections de prompt, avec la ou les branches attendues pour chaque cas. **Brouillon à relire et compléter par le référent médical.**
- Chaque cas passe dans le vrai graphe (LLM, embeddings, Qdrant) ; l'envoi WhatsApp et MongoDB sont simulés, rien n'est envoyé ni écrit en base. Qdrant doit être joignable, et chaque exécution consomme des tokens.
  ```powershell
  .venv\Scripts\python.exe -m tests.eval.run_eval --threshold 0.50
  ```
  Options : `--only urgence,injection` (catégories), `--concurrency 3`, `--max-reformulations 0` et `--max-tool-iterations 0` (comparaison sans reformulation ni outil).
- Sorties dans `tests/eval/results/` (ignoré par Git) : un JSON détaillé et un rapport Markdown (synthèse, urgences manquées, garde-fou, calibrage du seuil, réponses envoyées).

## Corpus Documentaire & Ingestion RAG
- **11 fiches Web officielles** (OMS, OMS AFRO, IDF) converties en Markdown individuel dans [`data/sources_markdown/`](data/sources_markdown/). Les 4 fiches IDF sont hors de la liste du CDC §7.2 ; leur maintien est acté par ADR-017.
- **24 guides cliniques complets en PDF** issus de l'OMS et d'OMS AFRO dans [`data/pdf/`](data/pdf/) (modules HEARTS, WHO PEN, lignes directrices hypertension, diabète, nutrition, sel, activité physique, obésité) : 8 en français, 16 en anglais. Le 2026-12-01, 12 PDF qui contenaient un autre document que celui annoncé ont été retirés et 10 remplacés (ADR-023).
- Collecte intégrale du corpus (scraping des pages Web et téléchargement des PDF) :
  ```powershell
  .venv\Scripts\python.exe scripts/ingest/scraper.py
  ```
- Ingestion dans Qdrant (extraction, chunking, embedding, indexation). En développement, lancer d'abord `docker compose up -d` et `ollama pull nomic-embed-text` :
  ```powershell
  .venv\Scripts\python.exe -m scripts.ingest.run_ingest --skip-scrape
  ```
  Options : `--web-only`, `--pdf-only`, `--skip-scrape`, `--skip-extract`, `--dry-run`. Chaque exécution remplace les anciens chunks des documents traités (ADR-014).
- Contrôles de source (ADR-023) : le scraper ne télécharge que la version IRIS dans la langue déclarée au catalogue et journalise le titre IRIS ; l'ingestion écarte un document dont la langue détectée diffère de la langue déclarée. Avec `--skip-*`, titre, thème et langue viennent du catalogue, pas du cache. Ces contrôles ne remplacent pas la relecture du contenu par le référent médical.
- Traçabilité dans MongoDB (ADR-013) : rapport d'exécution dans `ingestion_runs`, un document par source dans `source_documents`, événements `document_ingested` / `document_failed` dans `logs`. MongoDB doit être joignable, sauf en `--dry-run`.
- `scraped_docs.json` et `extracted_docs.json` sont des caches du texte extrait, utilisés par les options `--skip-*`. Ce ne sont pas des journaux.
- Validation médicale : le statut de chaque document est stocké dans `source_documents`.
  - `pending` à la création ou quand le contenu change ; `validated`, `rejected` ou `changes_requested` (correction demandée) par un validateur (ADR-027).
  - Seuls les chunks `validated` sont interrogés.
  - MongoDB fait foi ; le statut est recopié sur les points Qdrant du document sans recalcul d'embedding, et `index_sync` dit si la recopie a réussi (ADR-027).
  - Chaque ingestion se termine par une réconciliation de tous les statuts (`scripts.sync_statuses`).
  - Chaque décision et chaque remise en attente par l'ingestion sont tracées dans `document_reviews`, en ajout seul (ADR-027).
  - État au 2026-12-02, sur le nouveau cluster Atlas : 35 documents `validated` par décision du responsable du projet, dont 10 encore à relire par le référent médical, et 12 `rejected` (ADR-023).
- Relecture et décisions par le référent : voir « Validation du corpus » ci-dessus.

## Documentation
- [Journal des Décisions d'Architecture (ADR)](docs/decisions.md)
- [CDC de réalisation](docs/cdc_realisation.md) : ce qui est réellement construit, à comparer au CDC de départ.
