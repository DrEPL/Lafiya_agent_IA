# Lafiya - Assistant IA WhatsApp de Prévention Santé

Assistant WhatsApp d'information et d'orientation sur le **diabète** et l'**hypertension artérielle** dans la zone UEMOA.

## Principes clés & Limites cliniques
- **Information et orientation uniquement** : pas de diagnostic médical, pas de prescription thérapeutique.
- **Orientation vérifiée** : répertoires fixes de structures sanitaires et de numéros d'urgence validés.
- **Confidentialité** : pseudonymisation immédiate (`user_hash`), aucun texte médical ni numéro en clair dans les logs d'événements.
- **Corpus OMS validé** : génération appuyée sur une recherche RAG stricte de sources officielles validées par le référent médical.

## Architecture
- **Web API** : FastAPI (réception webhook Meta WhatsApp, déduplication Redis, mise en file Taskiq).
- **Worker** : Taskiq + LangGraph (triage, garde-fous, recherche vectorielle Qdrant, génération LLM Anthropic Haiku 5.5, identifiant dans `LLM_MODEL`).
- **Stockage opérationnel & Logs** : MongoDB Atlas piloté par Beanie 2.x sur le client asynchrone PyMongo (index TTL sur les événements). Collections : `logs`, `inbound_messages`, `user_profiles`, `answer_traces`, `source_documents`, `ingestion_runs`, `health_facilities`, `emergency_contacts`.
- **Cache & Déduplication** : Redis (TTL 7 jours sur les wamid).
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
- Processus Worker (Taskiq) :
  ```powershell
  .venv\Scripts\taskiq.exe worker app.tasks.broker:broker app.tasks.process_message
  ```
- Tests (unitaires, et intégration contre le Redis local, ignorée s'il est arrêté) :
  ```powershell
  .venv\Scripts\python.exe -m pytest
  ```

## Webhook WhatsApp (CDC §5, ADR-019)
- `GET /webhook` : vérification de l'abonnement par Meta (`hub.challenge` renvoyé si `hub.verify_token` vaut `WHATSAPP_VERIFY_TOKEN`).
- `POST /webhook` : signature `X-Hub-Signature-256` vérifiée sur le corps brut (403 sinon, et toujours 403 si `WHATSAPP_APP_SECRET` est vide), déduplication `dedup:{wamid}` en `SET NX EX` (7 jours), mise en file Taskiq, puis 200. Si la mise en file échoue, la clé est supprimée et la réponse est 500, pour que Meta renvoie le webhook.
- La tâche ne reçoit que `wamid`, `user_hash` et le type du message. Le texte et le numéro sont déposés dans Redis sous `payload:{wamid}` (TTL `PAYLOAD_TTL_SECONDS`, 24 heures), jamais dans MongoDB ni dans les logs.
- Événements plus anciens que `WEBHOOK_MAX_AGE_SECONDS` (7 jours) ignorés ; statuts et réactions journalisés sans mise en file.
- Timeline d'un message dans MongoDB : `logs.find({"message_id": "<wamid>"})`. Les événements sont écrits par lots (buffer, CDC §9.4).
- Le worker n'exécute encore que l'étape K1 (`worker_started`) : agent LangGraph et envoi WhatsApp à venir.

## Corpus Documentaire & Ingestion RAG
- **11 fiches Web officielles** (OMS, OMS AFRO, IDF) converties en Markdown individuel dans [`data/sources_markdown/`](data/sources_markdown/). Les 4 fiches IDF sont hors de la liste du CDC §7.2 ; leur maintien est acté par ADR-017.
- **26 guides cliniques complets en PDF** issus de l'OMS et d'OMS AFRO dans [`data/pdf/`](data/pdf/) (modules HEARTS, WHO PEN, lignes directrices hypertension, diabète, nutrition, sel, activité physique, obésité).
- Collecte intégrale du corpus (scraping des pages Web et téléchargement des PDF) :
  ```powershell
  .venv\Scripts\python.exe scripts/ingest/scraper.py
  ```
- Ingestion dans Qdrant (extraction, chunking, embedding, indexation). En développement, lancer d'abord `docker compose up -d` et `ollama pull nomic-embed-text` :
  ```powershell
  .venv\Scripts\python.exe -m scripts.ingest.run_ingest --skip-scrape
  ```
  Options : `--web-only`, `--pdf-only`, `--skip-scrape`, `--skip-extract`, `--dry-run`. Chaque exécution remplace les anciens chunks des documents traités (ADR-014).
- Traçabilité dans MongoDB (ADR-013) : rapport d'exécution dans `ingestion_runs`, un document par source dans `source_documents`, événements `document_ingested` / `document_failed` dans `logs`. MongoDB doit être joignable, sauf en `--dry-run`.
- `scraped_docs.json` et `extracted_docs.json` sont des caches du texte extrait, utilisés par les options `--skip-*`. Ce ne sont pas des journaux.
- Validation médicale : le statut de chaque document est stocké dans `source_documents` (`pending` à la création ou quand le contenu change, `validated` ou `rejected` par le référent médical). Seuls les chunks `validated` sont destinés à être interrogés. Un changement de statut n'atteint Qdrant qu'à l'ingestion suivante (ADR-006, ADR-013). État au 2026-11-23 : 37 documents `validated` par le référent médical, 3 `rejected` (ADR-015).

## Documentation
- [Journal des Décisions d'Architecture (ADR)](docs/decisions.md)
