# DECISIONS — Lafiya Agent IA

Les décisions récentes sont en haut. Une décision par bloc, ajout chronologique inverse.
Règle : si la réponse à "pourquoi ce choix ?" n'est pas ici, c'est une dette à régler avant la fin de la journée.

---

## 2026-11-24 — ADR-019 : Webhook WhatsApp, contenu des messages dans Redis et journalisation bufferisée

**Contexte** : Le CDC §5.2 [DÉCIDÉ] écrit `process_message_task.kiq(message_id, from_number, text)`, puis exige que les arguments de la tâche ne contiennent ni le texte ni le numéro en clair : le worker doit les relire depuis une « source sécurisée ». Le §8 exclut le texte des collections MongoDB tant que Q4 n'est pas tranchée. Le worker a pourtant besoin du texte pour répondre et du numéro pour envoyer. Le §5.7 [PROPOSÉ] demande en outre d'ignorer les événements trop anciens, sans fixer de seuil, alors que Meta renvoie les webhooks en échec pendant 7 jours au plus.

**Décision** :
- Contenu des messages : le webhook dépose le numéro, le texte, l'identifiant de réponse interactive et l'horodatage sous `payload:{wamid}` dans Redis, avec un TTL de 24 heures (`PAYLOAD_TTL_SECONDS`). La tâche reçoit seulement `wamid`, `user_hash` et `message_type`. Le worker relira ce contenu et le supprimera après l'envoi. Redis n'est pas exposé (§10.2) ; rien n'est écrit dans MongoDB ni dans les logs.
- Anti-rejeu : un événement plus ancien que 7 jours (`WEBHOOK_MAX_AGE_SECONDS`) est ignoré et journalisé `stale_event_ignored`. Le seuil égale la fenêtre de renvoi de Meta et le TTL de déduplication : aucun renvoi légitime n'est perdu.
- Signature : sans `WHATSAPP_APP_SECRET`, toutes les requêtes `POST /webhook` sont refusées (403).
- Déduplication (ADR-003) : `dedup:{wamid}` posé à `processing` en `SET NX EX` ; la fonction de passage à `done` (conservation du TTL) est prête pour le worker. En cas d'échec de dépôt ou de mise en file, les deux clés sont supprimées et la réponse est 500.
- Broker Taskiq : `RedisStreamBroker` (taskiq-redis), qui gère l'accusé de réception demandé au §5.4. Une tâche non acquittée est reprise après 10 minutes (`idle_timeout`). Les retries du §5.5 seront configurés avec le worker.
- Journalisation (ADR-008, §9.4, §9.5) : buffer en mémoire par processus, vidé par `insert_many` toutes les `LOG_BUFFER_SIZE` entrées ou `LOG_FLUSH_INTERVAL` secondes, et à l'arrêt. En cas d'échec d'écriture, les événements sont gardés pour le vidage suivant, dans la limite de 5 000. Les erreurs sont aussi écrites sur la sortie standard. Middleware ASGI pur qui émet `http_request` (méthode, chemin, code, durée, `message_id`).
- `webhook_received` et `signature_verified` précèdent la lecture du payload. Ils sont émis une fois par message, avec son wamid et leur heure réelle, pour que chaque timeline soit complète (§9.6).
- Les sondes `/health` et `/ready` sont journalisées au niveau DEBUG, filtré par défaut : appelées en boucle par la surveillance, elles rempliraient le cluster gratuit (§8.3).
- Événements ajoutés à la liste du §9.6 : `webhook_verified`, `webhook_verification_failed`, `webhook_invalid_json`, `stale_event_ignored`, `message_queue_failed`, `whatsapp_status`, `whatsapp_status_failed`, `reaction_received`, `http_request`.
- `inbound_messages` (état, tentatives) sera alimenté par le worker, pour ne pas ajouter d'écriture MongoDB bloquante dans le webhook.
- Initialisation de Beanie déplacée dans `app/core/database.py`, partagée par le web et le worker.

**Écart au CDC** : §5.2, forme `kiq(message_id, from_number, text)` non suivie, conformément à la phrase suivante du même paragraphe et au §10.4.

**Décideurs** : DrEPL (développeur) (2026-11-24).

---

## 2026-11-23 — ADR-018 : Retrait des dépendances inutilisées et version de Qdrant fixée

**Contexte** : Depuis ADR-016 et le passage à PyMongo asynchrone, `openai`, `langchain-openai` et `motor` ne sont plus importés nulle part. Par ailleurs, l'image `qdrant/qdrant:latest` du Docker Compose était restée en 1.17, alors que `qdrant-client` est en 1.20 : le client émet un avertissement à chaque connexion (il exige le même majeur et au plus une version mineure d'écart). Le healthcheck appelait `curl`, absent de l'image Qdrant : le conteneur était toujours marqué `unhealthy`.

**Décision** :
- `motor`, `langchain-openai` (dépendances principales) et `openai` (extra `scraper`) sont retirés de `pyproject.toml` et de l'environnement.
- `uv.lock` est régénéré. Le fichier commité était obsolète : 63 paquets seulement, sans `beanie`, `pymongo`, `qdrant-client` ni `langgraph`. Il en compte désormais 132.
- Image Qdrant fixée à `qdrant/qdrant:v1.20.2`, au lieu de `latest`, pour qu'une mise à jour ne casse pas l'environnement sans prévenir. Montée de version faite une version mineure à la fois (1.17.0, 1.18.3, 1.19.2, 1.20.2), en vérifiant à chaque étape la collection `lafiya_corpus_who` (statut `green`, 3 616 points).
- Healthcheck remplacé par un test du port 6333 via `bash`, présent dans l'image.

**Décideurs** : DrEPL (développeur) (2026-11-23).

---

## 2026-11-23 — ADR-017 : Maintien des fiches IDF dans le corpus, hors liste du CDC

**Contexte** : Le CDC §7.2 [DÉCIDÉ] limite les sources cibles aux fiches de l'OMS, à WHO IRIS et à l'OMS Afrique. ADR-010 a ajouté 4 fiches de la Fédération internationale du diabète (IDF), en anglais, sans que cet écart soit tranché.

**Décision** : Les 4 fiches IDF sont conservées dans le corpus. Elles ont été validées par le référent médical le 2026-11-23, avec les 33 autres documents.

**Écart au CDC** : §7.2, accepté.

**Décideurs** : DrEPL (développeur) (2026-11-23).

---

## 2026-11-23 — ADR-016 : Voyage AI remplace OpenAI pour les embeddings de production

**Contexte** : L'achat de crédits OpenAI n'aboutit pas, alors que le CDC (§4.1, §6.3) et ADR-006 prévoient `text-embedding-3-small`. Une clé Anthropic est disponible, mais Anthropic ne propose aucun modèle d'embeddings ; il recommande Voyage AI. Le LLM reste Anthropic Haiku 5.5 (ADR-005), sans changement.

**Options étudiées** : `bge-m3` via Ollama (gratuit, multilingue, mais Ollama à héberger en production), conserver `nomic-embed-text` (surtout entraîné sur l'anglais, alors que le corpus est majoritairement en français), Voyage AI (service géré, payant au-delà d'un quota gratuit).

**Décision** :
- Provider de production `voyage`, modèle `voyage-4` (« general-purpose and multilingual retrieval »), vecteurs de 1 024 dimensions, distance cosinus. Documentation Voyage consultée le 2026-11-23 : 200 millions de tokens gratuits, puis 0,06 $ par million ; une ingestion complète consomme environ 1,6 million de tokens.
- Appel direct de l'API REST (`POST https://api.voyageai.com/v1/embeddings`) avec `httpx`, déjà présent dans les dépendances : aucun SDK ajouté. `input_type="document"` à l'ingestion ; la recherche devra utiliser `input_type="query"`. `truncation=false` : un texte trop long échoue au lieu d'être tronqué en silence.
- Gestion d'erreurs : 401/403 arrête l'embedding ; 400/413/422 déclenche le repli chunk par chunk (ADR-014) ; 429 fait attendre le délai `Retry-After` (60 s par défaut) puis réessayer, y compris pendant le repli. Un chunk n'est jamais écarté pour une raison de quota : après 30 attentes consécutives, l'embedding s'arrête proprement et les chunks non traités apparaissent dans `ingestion_runs`. La taille des lots (`EMBEDDING_BATCH_SIZE`) est réglable.
- Quota constaté le 2026-11-23 : sans moyen de paiement, presque toutes les requêtes reçoivent un 429 (11 chunks sur 32 en 8 min 30) ; un compte avec moyen de paiement (Tier 1) a vectorisé les 55 chunks web en 81 s.
- Ollama `nomic-embed-text` reste disponible en développement (`EMBEDDING_PROVIDER=ollama`). Les deux espaces vectoriels sont incompatibles : changer de provider impose de recréer la collection Qdrant.
- Le code OpenAI est retiré. Les scripts d'ingestion lisent désormais leur configuration dans `.env` via `get_settings()`, comme l'application : auparavant, `os.getenv` ignorait ce fichier.

**Écart au CDC** : §4.1 et §6.3 (`text-embedding-3-small`, 1 536 dimensions) ne sont plus suivis sur ce point.

**Décideurs** : DrEPL (développeur) (2026-11-23).

---

## 2026-11-19 — ADR-015 : Retrait de 4 PDF du corpus (fichiers erronés et PDF non exploitable)

**Contexte** : L'examen des chunks rejetés à l'embedding a montré que trois PDF ne correspondaient pas à leur entrée du catalogue : le handle IRIS pointait vers un autre document. Un quatrième PDF ne contenait pas de texte extractible.

| Fichier du catalogue | Contenu réel |
|---|---|
| `OMS_Indicateurs_Suivi_Diabete_Etablissements_Sante.pdf` (`10665/374668`) | Rapport sur la tuberculose, OMS Pacifique occidental, en chinois |
| `OMS_Lignes_Directrices_Substituts_Sel_Faible_Sodium.pdf` (`10665/375782`) | Compte rendu d'atelier sur les soins primaires, OMS Pacifique occidental |
| `OMS_Approches_Prevention_Obesite_Population.pdf` (`10665/75153`) | Étude « Tobacco and Poverty in the Philippines » |
| `OMS_Suivi_Maladies_Non_Transmissibles_Etablissements_Sante.pdf` (`10665/358814`) | PDF sans texte extractible (scanné probable) |

**Décision** :
- Retrait des 4 entrées du catalogue `sources.py` et des 4 fichiers de `data/pdf/`. Le corpus compte désormais 26 PDF et 11 fiches Web.
- Suppression des 701 points Qdrant correspondants.
- Dans MongoDB, les trois documents indexés passent en `rejected` au lieu d'être effacés : `source_documents` est à conservation permanente (CDC §8.1). Un événement `document_removed` est consigné dans `logs` pour chacun, avec le motif.
- Le pipeline filtre désormais les caches (`scraped_docs.json`, `extracted_docs.json`) par le catalogue : une source retirée ne peut pas être réintroduite par un cache.

**Conséquence** : les trois sujets visés (indicateurs de suivi du diabète, substituts du sel, prévention de l'obésité) ne sont plus couverts par ces documents. Les bons documents restent à identifier sur IRIS.

**Décideurs** : DrEPL (développeur) (2026-11-19).

---

## 2026-11-18 — ADR-014 : Nettoyage des artefacts de mise en page et robustesse de l'embedding

**Contexte** : La réindexation des PDF a laissé 128 chunks hors de Qdrant. Ollama refusait 5 chunks (« input length exceeds the context length »), presque tous des sommaires à points de suite (`Contents ........ 52`). Le découpage compte les tokens avec cl100k, qui compresse ces suites, alors que le tokenizer de `nomic-embed-text` compte chaque caractère. Chaque refus faisait abandonner tout le lot de 32 chunks après 5 tentatives inutiles.

**Décision** :
- Nettoyage avant découpage (CDC §7.3 étape 9) : suppression des points de suite, ellipses répétées et lignes de soulignés. Les points de ponctuation ordinaires et les ellipses de trois points sont conservés. Le `document_hash` reste calculé sur le texte brut extrait.
- Embedder : une erreur liée au contenu n'est plus réessayée. Un lot en échec est repris chunk par chunk, et seul le chunk fautif est écarté et journalisé.
- Remplacement des chunks d'un document (CDC §7.5) : avant l'écriture, les anciens points des documents traités sont supprimés par `document_id`, avec un index de charge utile dédié. Un nouveau découpage ne laisse plus de chunks orphelins.

**Décideurs** : DrEPL (développeur) (2026-11-18).

---

## 2026-11-18 — ADR-013 : Traçabilité de l'ingestion dans MongoDB (source_documents, ingestion_runs, logs)

**Contexte** : Le pipeline d'ingestion écrivait son rapport dans un fichier JSON local et ne laissait aucune trace dans MongoDB, alors que le CDC prévoit des collections dédiées (§8.1) et une journalisation de chaque document (§7.3 étape 13, §7.5, §9.2). En parallèle, l'API ne pouvait pas démarrer : Beanie 2.x n'accepte plus le client Motor (`TypeError` à `init_beanie`).

**Décision** :
- Ajout des modèles `SourceDocument` (`source_documents`) et `IngestionRun` (`ingestion_runs`) tels que définis au CDC §8.2. `IngestionRun` reprend en plus les champs de l'ancien rapport JSON (durée, provider, modèle d'embedding, collection).
- Le statut de validation médicale vit dans `source_documents`, pas dans le code. L'ingestion crée chaque document en `pending` et le repasse en `pending` si son `document_hash` change. Seul le référent médical le passe en `validated` ou `rejected`.
- Avant le chunking, le pipeline lit `source_documents` pour attribuer le statut aux chunks. Cette lecture vérifie aussi la connexion : sans MongoDB, l'ingestion s'arrête avant l'embedding (sauf `--dry-run`).
- En fin d'exécution, même en cas d'échec : mise à jour de `source_documents`, insertion d'un `IngestionRun`, et écriture groupée (`insert_many`) des événements `document_ingested`, `document_failed` et `ingestion_failure` dans `logs`, source `scraper`, sans texte de document.
- Le fichier `last_ingest_report.json` n'est plus produit. `scraped_docs.json` et `extracted_docs.json` restent des caches de texte extrait, pas des journaux.
- Passage de Motor au client asynchrone PyMongo (`AsyncMongoClient`) dans `main.py`, `health.py` et le pipeline, conformément au CDC §8.1.

**Limites connues** : le mode incrémental du CDC §7.5 (ne traiter que les `content_hash` absents) n'est pas encore implémenté ; chaque exécution est en mode `full`.

**Décideurs** : CDC technique v0.2 (§7.3, §7.5, §7.6, §8.1, §8.2, §9.2) + DrEPL (développeur) (2026-11-18).

---

## 2026-11-18 — ADR-012 : Alignement du code d'ingestion et de configuration sur les ADR

**Contexte** : Une relecture des ADR a révélé des écarts entre les décisions consignées et le code existant.

**Décision** :
- Métadonnées Qdrant conformes à ADR-006 et au CDC §7.4 : `source_url`, `document_title`, `publication_date`, `language`, `status`, `chunk_index`, `content_hash`, `document_id`, `document_hash`, `embedding_model`, `corpus_version`. Index de charge utile `keyword` sur `language` et `status` (CDC §6.3).
- Statut de validation `pending` par défaut, stocké dans la collection MongoDB `source_documents` (voir ADR-013). Un document ne passe à `validated` qu'après relecture par le référent médical ; la pré-validation par le développeur (ADR-010) ne suffit pas. Aucune date de publication n'est inventée : le champ reste vide tant qu'elle n'est pas renseignée.
- Embeddings OpenAI en production ramenés à 1 536 dimensions (le code utilisait 512, contraire à ADR-006).
- Index TTL des logs calculé depuis `LOG_RETENTION_DAYS` au lieu d'une valeur codée en dur (ADR-008).
- Modèle LLM par défaut corrigé en Haiku 5.5 (`claude-haiku-5-5`), conformément au CDC §4.1 et §6.4 (voir ADR-005).
- `.env.example` complété avec les variables lues par le code (`EMBEDDING_PROVIDER`, `OLLAMA_BASE_URL`, `OLLAMA_EMBED_MODEL`, `QDRANT_LOCAL_URL`, `CORPUS_VERSION`) ; `EMBEDDING_MODEL` remplace `OPENAI_EMBED_MODEL` (ADR-009).
- Conversions PDF (`data/extracted/`, `extracted_docs.json`) et rapport d'ingestion exclus de Git (ADR-009).

**Conséquence** : la collection locale existante (anciens noms de champs, sans `status`) doit être réindexée.

**Décideurs** : DrEPL (développeur) (2026-11-18).

---

## 2026-11-18 — ADR-011 : Mode développement local pour le RAG (Ollama + Qdrant Docker)

**Contexte** : Les embeddings OpenAI et Qdrant Cloud sont payants ou contingentés, alors que la phase de développement demande des réingestions fréquentes du corpus.

**Décision** :
- Le provider d'embedding est choisi par `EMBEDDING_PROVIDER` : `ollama` en développement (`nomic-embed-text`, 768 dimensions, local et gratuit), `voyage` en production (Voyage AI `voyage-4`, 1 024 dimensions, voir ADR-016 ; initialement `openai`, `text-embedding-3-small`).
- Qdrant tourne en local via Docker Compose (`QDRANT_LOCAL_URL`, port 6333) ; Qdrant Cloud reste la cible de production (`QDRANT_URL`).
- Les deux espaces vectoriels sont incompatibles : changer de provider impose de recréer la collection. `upsert.py` refuse d'écrire dans une collection de dimension différente.

**Décideurs** : DrEPL (développeur) (2026-11-18).

---

## 2026-11-12 — ADR-010 : Constitution et pré-validation du corpus documentaire RAG (30 PDF officiels + 11 fiches Web)

**Contexte** : Alimentation de la base de connaissances vectorielle Qdrant Cloud pour le RAG. Nécessité d'assurer une couverture médicale solide, rigoureuse et exclusivement fondée sur des sources d'autorité pour la prévention du diabète et de l'hypertension artérielle en Afrique / UEMOA.

**Décision** :
- Rejet formel du crawling Web non guidé afin d'exclure tout risque d'ingérer des sources commerciales, non vérifiées ou erronées.
- Constitution d'un catalogue unifié à deux niveaux dans `scripts/ingest/sources.py` :
  1. **11 fiches Web de référence** (OMS, OMS AFRO, IDF) scrapées et exportées en Markdown individuel dans `data/sources_markdown/`.
  2. **30 guides cliniques complets en PDF** (rapports mondiaux, protocoles HEARTS, WHO PEN, lignes directrices sodium/sel, activité physique, obésité et Afrique) téléchargés directement depuis le référentiel institutionnel de l'OMS (`iris.who.int`) dans `data/pdf/` (~66 Mo).
- Principe de pré-validation humaine : les documents bruts sont inspectés et validés par le développeur avant les étapes de découpage en chunks et d'embedding vectoriel.

**Décideurs** : DrEPL (développeur) (2026-11-12).

---

## 2026-11-09 — ADR-009 : Initialisation Git, GitHub et politique de commit sans signature

**Contexte** : Démarrage du projet Lafiya. Mise sous contrôle de version du code, sécurisation des secrets et alignement avec le dépôt distant GitHub.

**Décision** :
- Initialisation du dépôt local sur la branche principale `main` et liaison au dépôt distant `https://github.com/DrEPL/Lafiya_agent_IA.git`.
- Fichier `.gitignore` exhaustif interdisant strictement l'indexation de secrets (`.env`, `.env.*`), d'environnements virtuels (`.venv`), de caches (`__pycache__`, `.ruff_cache`, `.pytest_cache`) et de conversions temporaires de documents.
- Fichier `.env.example` modèle documentant toutes les variables nécessaires sans aucune valeur secrète.

**Pourquoi** : Garantir une traçabilité rigoureuse, empêcher toute fuite de secret dès le premier commit et respecter le protocole de validation humaine défini dans les règles de collaboration.

**Décideurs** : DrEPL (développeur) (2026-11-09).

---

## 2026-11-09 — ADR-008 : Journalisation asynchrone bufferisée en MongoDB

**Contexte** : Reconstitution de la timeline complète de chaque message entrant (`webhook_received` jusqu'à `whatsapp_sent` ou `whatsapp_failed`) sans impacter la réactivité imposée par Meta (acquit HTTP 200 en moins de 3 secondes).

**Problème** : Un appel `await LogEntry.insert()` synchrone à chaque étape intermédiaire ajouterait des allers-retours réseau bloquants incompatibles avec les contraintes de latence.

**Décision** :
- Mise en œuvre d'un buffer en mémoire (queue asyncio / liste locale) vidant les entrées par lots via `insert_many` dans la collection MongoDB `logs`.
- Déclenchement du flush selon deux seuils : toutes les 50 entrées (`LOG_BUFFER_SIZE`) ou toutes les 5 secondes (`LOG_FLUSH_INTERVAL`).
- Index TTL MongoDB sur le champ `timestamp` pour purger automatiquement les logs au terme de la période de rétention (`LOG_RETENTION_DAYS`, fixé à 30 jours pour préserver le quota de 512 Mo du cluster gratuit Atlas).
- Aucun texte de message ni numéro en clair dans les champs de détail des logs (`detail`), seul le `user_hash` est utilisé.

**Décideurs** : CDC technique v0.2 (§8.2, §8.3, §9.4, §9.7) + DrEPL (développeur) (2026-11-09).

---

## 2026-11-09 — ADR-007 : Garde-fous post-génération stricts et déterministes (Sécurité Clinique)

**Contexte** : Lafiya est un outil d'information et d'orientation grand public en santé publique (diabète, HTA). Il ne constitue pas un dispositif médical ni un outil de téléconsultation.

**Règle fondatrice, non négociable** :
- Zéro diagnostic (« vous souffrez de », « il s'agit de »).
- Zéro prescription ni modification de traitement (« prenez », « augmentez la dose »).
- Zéro interprétation d'examens ou d'images médicales.
- Toute urgence médicale (douleur thoracique, dyspnée aiguë, signes neurologiques) interrompt immédiatement la génération standard et déclenche une réponse directe orientant vers les urgences locales (`emergency_contacts`).

**Implémentation du garde-fou (nœud post-génération)** :
- Contrôle déterministe par expressions régulières et règles de filtrage avant tout envoi WhatsApp.
- En cas de violation détectée, la réponse du LLM est intégralement rejetée et substituée par un message de repli sécurisé standardisé.
- Événement consigné immédiatement dans les logs (`guardrail_failed` ou `safety_rule_triggered`).

**Décideurs** : CDC technique v0.2 (§3.1, §3.2, §3.3, §3.4) + DrEPL (développeur) (2026-11-09).

---

## 2026-11-09 — ADR-006 : RAG strict sur corpus OMS validé et gestion de l'absence de source

**Contexte** : L'assistant doit délivrer des informations médicalement validées, fiables et culturellement adaptées sur le diabète et l'hypertension artérielle en zone UEMOA.

**Décision** :
- Le corpus documentaire est constitué exclusivement de documents officiels de l'Organisation Mondiale de la Santé (OMS/WHO Fact Sheets, WHO IRIS, WHO AFRO).
- Pipeline d'ingestion hors ligne : extraction, nettoyage, découpage en chunks (500 à 800 tokens, overlap 50-100 tokens), génération de vecteurs via `text-embedding-3-small` (1 536 dimensions) et stockage dans Qdrant Cloud. Mise à jour du 2026-11-23 : embeddings de production assurés par Voyage AI `voyage-4` (1 024 dimensions), voir ADR-016.
- Indexation avec métadonnées obligatoires : `source_url`, `document_title`, `publication_date`, `language`, `status=validated`, complétées par `chunk_index`, `content_hash`, `document_id`, `document_hash`, `embedding_model` et `corpus_version` (CDC §7.4, voir ADR-012). Seuls les chunks validés par le référent médical sont interrogés.
- Règle anti-hallucination : Si aucun extrait pertinent n'atteint le seuil de similarité (`RAG_SCORE_THRESHOLD`), le LLM n'est pas sollicité pour inventer une réponse. Le système renvoie un message standard d'indisponibilité de source avec orientation de consultation.

**Décideurs** : CDC technique v0.2 (§6.3, §6.5, §7.1, §7.4) + DrEPL (développeur) (2026-11-09).

---

## 2026-11-09 — ADR-005 : Orchestration d'agent par LangGraph et modèle Anthropic Haiku 5.5

**Contexte** : Le parcours de traitement d'une question nécessite des branchements conditionnels stricts (détection d'urgence, filtrage hors périmètre, triage linguistique, recherche RAG, évaluation de sécurité).

**Décision** :
- Utilisation de LangGraph pour modéliser le graphe d'états d'exécution.
- Nœuds du graphe : `triage` -> `safety_rules` -> (`direct_reply` | `retrieve` -> `generate` -> `guardrail`) -> `send_whatsapp`.
- Modèle LLM de génération : Anthropic Haiku 5.5 (identifiant `claude-haiku-5-5`, configuré via la variable d'environnement `LLM_MODEL`). Choisi pour son ratio coût/vitesse et sa rigueur dans le respect des prompts système sous contrainte.
- Correction du 2026-11-18 : la première rédaction mentionnait Claude 3.5 Haiku, alors que le CDC (§4.1, §6.4) retient Haiku 5.5.
- Prompt système intégrant l'interdiction de diagnostic/prescription et obligeant à répondre uniquement à partir des extraits fournis.

**Décideurs** : CDC technique v0.2 (§4.1, §6.1, §6.4) + DrEPL (développeur) (2026-11-09).

---

## 2026-11-09 — ADR-004 : Pseudonymisation immédiate et protection de la vie privée (RGPD / Données de santé)

**Contexte** : Traitement de données de santé sur un canal de messagerie grand public (WhatsApp). Respect impératif de la vie privée et limitation stricte de la conservation des données personnelles identifiables.

**Décision** :
- Le numéro de téléphone de l'utilisateur n'est jamais stocké en clair en base de données.
- Dès la réception du webhook, calcul d'un `user_hash = HMAC-SHA256(phone_number, USER_HASH_SECRET)`.
- Seul `user_hash` sert de clé d'identification dans les collections `user_profiles` et les traces de messages. Le numéro réel n'est relu qu'au moment précis de l'appel d'envoi vers l'API WhatsApp Graph.
- Commande `STOP` supportée nativement : suppression ou désactivation du profil utilisateur sur simple demande.
- Aucun contenu de message libre n'est journalisé dans les logs techniques standards.

**Décideurs** : CDC technique v0.2 (§8.2, §10.4) + DrEPL (développeur) (2026-11-09).

---

## 2026-11-09 — ADR-003 : Déduplication et idempotence par Redis (TTL 7 jours)

**Contexte** : Meta WhatsApp Cloud API peut rejouer un même webhook en cas de délai de réponse HTTP ou de coupure réseau, pendant une fenêtre pouvant atteindre 7 jours.

**Problème** : Risque d'envoyer plusieurs fois la même réponse à l'utilisateur ou d'exécuter des requêtes LLM redondantes et coûteuses.

**Décision** :
- Déduplication au niveau de la couche Web FastAPI dès réception du webhook via une clé Redis atomique `dedup:{wamid}` (`SET NX EX`).
- TTL de la clé fixé à 7 jours (604 800 secondes) pour couvrir intégralement la fenêtre de retry de Meta.
- États de la clé : `processing` lors de la prise en charge, puis `done` après traitement.
- En cas de détection d'un doublon : retour immédiat d'un code HTTP 200 OK à Meta et arrêt du traitement, avec émission de l'événement `duplicate_detected`.

**Décideurs** : CDC technique v0.2 (§5.2, §5.3) + DrEPL (développeur) (2026-11-09).

---

## 2026-11-09 — ADR-002 : Persistance opérationnelle via MongoDB Atlas et ODM Beanie 2.x

**Contexte** : Besoin d'un stockage flexible, asynchrone et persistant pour les événements de journalisation (`LogEntry`), le suivi d'état des messages (`InboundMessage`), les profils pseudonymes (`UserProfile`), les répertoires de santé (`HealthFacility`), les traces d'audit (`AnswerTrace`), les documents sources et leur validation (`SourceDocument`) et les rapports d'ingestion (`IngestionRun`).

**Décision** :
- Utilisation de MongoDB Atlas (cluster gratuit au stade prototype) avec l'ODM Beanie 2.x sur le client asynchrone de PyMongo (`AsyncMongoClient`), conformément au CDC §8.1.
- Correction du 2026-11-18 : la première rédaction mentionnait le driver Motor, que Beanie 2.x ne prend plus en charge (voir ADR-013).
- Remplacement des structures relationnelles héritées d'anciennes versions par des documents Pydantic typés avec initialisation via le cycle de vie FastAPI (`lifespan`).
- Création automatique des index au démarrage de l'application (index uniques sur `wamid`, `user_hash` et index TTL automatiques sur les dates d'expiration).
- Tâche quotidienne automatisée (planificateur) effectuant un `find_one` pour maintenir actif le cluster Atlas et prévenir la mise en veille automatique après 30 jours d'inactivité.

**Décideurs** : CDC technique v0.2 (§4.1, §4.4, §8.1, §8.2) + DrEPL (développeur) (2026-11-09).

---

## 2026-11-09 — ADR-001 : Architecture découplée Web (FastAPI) et Worker (Taskiq + Redis)

**Contexte** : Meta WhatsApp impose un acquittement strict du webhook HTTP en moins de 3 secondes sous peine d'échec de distribution et de renvois en boucle. L'exécution d'un pipeline complet (triage, recherche vectorielle Qdrant, génération LLM Claude, contrôle de garde-fou) excède fréquemment cette durée.

**Décision** :
- Séparation stricte de l'application en deux processus découplés :
  1. **Processus Web (FastAPI)** : vérification de la signature HMAC-SHA256 (`X-Hub-Signature-256`), déduplication Redis, mise en file de la tâche via Taskiq, et retour immédiat d'un code 200 OK à Meta.
  2. **Processus Worker (Taskiq)** : dépilage de la tâche depuis Redis, exécution du graphe LangGraph (recherche RAG, appels LLM, garde-fous) et appel de l'API Graph Meta pour expédier la réponse.
- Aucune opération d'inférence LLM ni de recherche vectorielle n'est exécutée dans le cycle de requête Web.

**Décideurs** : CDC technique v0.2 (§4.1, §4.2, §5.2) + DrEPL (développeur) (2026-11-09).
