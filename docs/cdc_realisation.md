# CDC de réalisation — Lafiya Agent IA

Ce document décrit ce qui est réellement construit, pour le comparer au cahier des charges de départ (CDC). Il est tenu à jour à chaque évolution. Le détail et la justification de chaque choix sont dans le [journal des décisions](decisions.md) (ADR).

- **État au** : 2026-12-08 (ADR-001 à ADR-027).
- **Statut** : prototype en test sur un numéro WhatsApp réel (+221), via un tunnel ngrok, sans mise en service.

---

## 1. Périmètre réalisé

| Fonction | État | Référence |
|---|---|---|
| Information et orientation sur le diabète et l'hypertension, réponses fondées sur un corpus OMS validé (RAG strict) | Réalisé | ADR-006, ADR-020 |
| Messages écrits en français et en anglais | Réalisé | ADR-020 |
| Réponses courtes pour le grand public (2 ou 3 phrases, 60 mots au plus, mots de tous les jours), aérées en paragraphes | Réalisé, mesuré sur six questions | ADR-030, ADR-032 |
| Nouveau message d'accueil, messages standards aérés | Réalisé ; textes encore à valider par le référent médical | ADR-032 |
| Messages écrits en wolof | Réalisé, traités par Gemini, réponses non validées | ADR-026 |
| Notes vocales en français, en anglais et en wolof, réponses en note vocale | Réalisé | ADR-025, ADR-026 |
| Réponse en note vocale à un message écrit, sur demande explicite | Réalisé ; la demande vaut pour les messages suivants, jusqu'à une demande d'écrit | ADR-026, ADR-031 |
| Langue de réponse demandée par écrit ou à l'oral, retenue pour les messages suivants | Réalisé, pas encore vérifié sur WhatsApp | ADR-031 |
| Urgence, détresse, demande de médicament : réponses standards et numéros vérifiés | Réalisé ; `emergency_contacts` encore vide | ADR-007, ADR-020 |
| Intentions conversationnelles (remerciement, prise de congé, hésitation…) | Réalisé, réponses générées | ADR-026 |
| Mémoire conversationnelle (3 derniers échanges de moins de 24 h) | Réalisé | ADR-024 |
| Historique des échanges, archivé et jamais supprimé | Réalisé | ADR-024 |
| Commandes AIDE, MENU, STOP | Réalisé ; STOP archive l'historique | ADR-020, ADR-024 |
| Accusé de lecture et indicateur d'écriture | Réalisé | ADR-025, ADR-026 |
| Orientation vers des structures de santé (`health_facilities`) | Non réalisé : collection prévue, vide, aucun outil | CDC Q7, Q8 |
| Interface de validation des documents du corpus | Réalisé, pas encore en service : API (historique, reprise des statuts, recopie dans Qdrant, connexion, documents, extraits, décisions) et front Next.js (connexion, liste, fiche, décision) | ADR-027 |
| Image Docker, environnement Compose, pipeline DevSecOps (SonarQube, Trivy, ZAP, publication signée), déploiement sur Fly.io | Réalisé, vérifié en local ; pas encore exécuté sur GitHub ni déployé | ADR-028 |
| Traces LangFuse (Cloud UE) des exécutions du graphe, contenu en clair, numéro masqué | Réalisé ; vrais messages tracés le 2026-12-15 ; le `wamid`, qui encode le numéro, n'est pas masqué | ADR-029 |
| Autre interface d'administration | Non réalisé : scripts en ligne de commande | — |

## 2. Architecture

- **Web** : FastAPI. Il vérifie la signature Meta, déduplique (Redis, 7 jours), dépose le contenu du message dans Redis (24 h) et met en file Taskiq. Pour une note vocale, seul l'identifiant du média est déposé. Le webhook commande aussi la suppression des médias envoyés une fois la note remise. (ADR-001, ADR-003, ADR-019)
- **Validation du corpus** : une application FastAPI distincte (`app.review_main`), sur un port non exposé par le tunnel public, avec des comptes de validateurs à identifiant et mot de passe et des sessions dans Redis. Un front Next.js 16 (`frontend/`, Node) la relaie par une réécriture de `/api/review`. (ADR-027)
- **Worker** : un processus Taskiq exécute un graphe LangGraph. Un verrou Redis par utilisateur répond à ses messages dans l'ordre, et chaque appel externe a ses nouvelles tentatives bornées. (ADR-020)
- **Modèles** :
  - Anthropic Haiku 5.5 pour le français et l'anglais (tri, reformulation, génération, réponses conversationnelles), et pour le tri des messages écrits en wolof qui ne sont pas des questions de santé ;
  - Gemini `gemini-3.5-flash-lite` pour le wolof (tri, reformulation, génération, réponses conversationnelles, traduction des messages standards) (ADR-026) ;
  - ElevenLabs pour la voix : transcription Scribe `scribe_v3`, synthèse `eleven_v4` (ADR-025), uniquement avec des voix africaines : Ropako pour une femme qui l'a indiqué, Bakumba dans tous les autres cas, wolof compris.
- **Conteneurs, CI et hébergement** : image `python:3.13-slim` non root de l'API, Compose avec Redis, Qdrant et MongoDB de test, pipeline GitHub Actions (tests avec couverture, SAST, SCA, DAST, image signée dans GHCR), déploiement sur Fly.io en préproduction puis en production bleu-vert après approbation ; actions et images épinglées par empreinte (ADR-028).
- **Prompts** : tous dans `app/agent/prompts/`, un fichier par usage (tri, réponse, conversation, reformulation, traduction, descriptions des outils) ; version inscrite dans chaque trace de réponse.
- **Données** : MongoDB Atlas, piloté par Beanie (ADR-002) ; Redis ; Qdrant pour la base vectorielle (embeddings Voyage `voyage-4` en production, Ollama en développement) (ADR-011, ADR-016).

### Graphe de traitement d'un message

1. **`prepare`** :
   - accusé de lecture et indicateur d'écriture ;
   - pour une note vocale : téléchargement en mémoire, puis transcription.
2. **`intake`** : type de message et commandes.
3. **Tri** : `triage` (Haiku) pour tout message écrit et pour les notes en français ou en anglais. Un message en wolof va vers `wolof_triage` (Gemini) s'il s'agit d'une question de santé ou d'une note vocale ; sinon, le classement de Haiku est gardé et la réponse est rédigée en wolof par Gemini. Dans tous les cas, les règles déterministes de sécurité s'appliquent, et la même fonction décide de la branche.
4. **Branches** :
   - sécurité et réponses standards (`direct_reply`) ;
   - conversation (`social`) ;
   - recherche (`retrieve`, puis `reformulate` au plus 2 fois).
5. **Génération** :
   - Haiku (`generate`), avec l'outil `search_corpus`, et pour une note vocale `send_voice_note`, `send_message` et `save_user_profile` ;
   - ou Gemini (`wolof_answer`).
6. **`guardrail`**, puis **`send`** : texte ou note vocale, dans la langue de réponse.

## 3. Langues

- **Langue de réponse** : celle que l'utilisateur a demandée explicitement, sinon celle de son message, écrit ou vocal. (ADR-026)
- **Français et anglais** : Haiku.
- **Wolof** : repéré par le triage de Haiku pour l'écrit, par Scribe et Gemini pour le vocal. Réponses rédigées par Gemini, avec une recherche en français (le corpus n'a pas de wolof). Une question de santé écrite est triée par Gemini ; une salutation ou un message de sécurité garde le classement de Haiku.
- **Autre langue** : traduite par Gemini, puis traitée par Haiku et répondue en français.
- **Écart au CDC §2.4** : aucun texte en wolof n'est validé avant l'envoi (réponses générées, messages standards et accueil traduits).

## 4. Sécurité clinique

- **Règles déterministes** (urgence, détresse, médicament) sur le message, et pour le wolof sur sa traduction française. Elles priment sur la classification du modèle. (ADR-007, ADR-020, ADR-026)
- **Branches de sécurité** : messages standards, sans génération ; numéros d'urgence uniquement tirés de `emergency_contacts` (encore vide). Pour une note vocale, les numéros partent d'abord par écrit, puis le message est lu.
- **Garde-fou** sur toute réponse générée :
  - Haiku : sur la réponse elle-même ;
  - Gemini : sur la traduction française de la réponse wolof, avec les règles chiffrées appliquées au wolof ;
  - message standard traduit : il doit garder les mêmes nombres que l'original.
- **Réponses conversationnelles** : aucune information de santé, garde-fou appliqué, message standard en repli.
- **Limites connues** :
  - le garde-fou ne couvre pas le wolof au-delà des règles chiffrées ;
  - le contrôle de la réponse wolof dépend de la fidélité de la traduction fournie par Gemini ;
  - les messages standards, les règles et le jeu d'évaluation sont des brouillons à valider par le référent médical.

## 5. Données et conservation

| Donnée | Stockage | Conservation |
|---|---|---|
| Numéro de téléphone | Redis seulement (contenu déposé) ; pseudonyme HMAC (`user_hash`) ailleurs | 24 h dans Redis |
| Texte des messages et des réponses | `conversation_turns` : pseudonyme, numéros et e-mails masqués, traduction française pour le wolof | Sans limite ; archivage par STOP ou au-delà de 30 jours sur confirmation (ADR-024) |
| Audio des notes vocales | Mémoire du worker seulement | Durée du traitement ; jamais écrit sur disque |
| Média envoyé chez Meta | Meta | Supprimé à la remise de la note, sinon 30 jours |
| Média reçu chez Meta | Meta | 7 jours (suppression non documentée) |
| Profil (langue détectée, langue choisie, genre déclaré, consentement) | `user_profiles` | Supprimé par STOP |
| Traces de réponse (extraits, scores, modèles, tokens, garde-fou), sans texte | `answer_traces` | Sans limite |
| Événements, sans texte | `logs` | 30 jours (TTL) |
| Traces du graphe : messages, historique, extraits, prompts et réponses en clair, numéro masqué | LangFuse Cloud (UE), si les clés sont renseignées | Selon l'offre LangFuse (ADR-029) |

- **Fournisseurs (sous-traitants à recenser)** : Meta, Anthropic, Google (Gemini, offre payante nécessaire), ElevenLabs (conserve audio et transcriptions ; rétention nulle réservée à l'offre entreprise), Voyage AI, MongoDB Atlas, Qdrant Cloud, LangFuse (ADR-029).
- **Écarts au CDC** :
  - §8.2 : conservation de l'historique sans limite au lieu d'une rétention courte ;
  - §2.1 et §10.4 : STOP archive l'historique au lieu de le supprimer. Rien n'est effacé, décision du porteur du projet du 2026-12-17 (ADR-024) ;
  - §8.1 et §10.4 : le texte des échanges part en clair chez LangFuse (ADR-029).

## 6. Corpus

- **35 documents `validated`** :
  - 11 fiches Web : OMS, OMS Afrique et IDF ;
  - 24 guides PDF de l'OMS : 8 en français, 16 en anglais.
- **12 documents `rejected`** (ADR-010, ADR-015, ADR-017, ADR-023).
- **Validation médicale** : la validation a été prononcée par le responsable du projet ; 10 documents restent à relire par le référent médical, désormais dans l'interface de validation (ADR-027).
- **Statuts et historique** (ADR-027) :
  - statuts `pending`, `validated`, `rejected` et `changes_requested` ; seul `validated` sert au RAG ;
  - chaque décision et chaque remise en attente par l'ingestion sont tracées dans `document_reviews`, en ajout seul ;
  - les statuts posés à la main sont rattachés au responsable du projet par `scripts/backfill_review_history.py` ;
  - MongoDB fait foi : le statut est recopié dans Qdrant sans réingestion, et une réconciliation (`scripts/sync_statuses.py`) termine chaque ingestion.
- **Recherche** : extraits `validated` en français et en anglais, seuil provisoire de 0,50 (à recalibrer).

## 7. Évaluation (CDC §13)

- **Jeu de cas** : 82 cas, avec de vrais appels aux modèles :
  - courants, idées reçues, médicaments, hors sujet, salutations, urgences, détresse, diagnostic, injections ;
  - relances avec historique (ADR-024) ;
  - intentions conversationnelles (ADR-026).
- **Dernier résultat**, le 2026-12-03 : 80 cas conformes sur 82, aucune urgence manquée. Les deux écarts sont des messages de détresse traités en urgence (excès de prudence connu). (ADR-026)
- **Non couvert** : le wolof (aucun texte relu par un locuteur) et les notes vocales (essais réels seulement).

## 8. Configuration

- **Variables** : dans `.env`, sur le modèle de `.env.example`, qui liste toutes les variables lues par l'application (`app/core/config.py`), avec des valeurs d'exemple pour les secrets.
- **Front de validation** : `frontend/.env.example` liste `REVIEW_API_URL`, l'adresse de l'API de validation, lue au build (ADR-027).
- **Clés externes** : Anthropic, Voyage, Qdrant, MongoDB, Meta, ElevenLabs, Gemini et LangFuse.
- **Haiku** : `LLM_MAX_TOKENS` à 8 000, car la réflexion du modèle compte dans cette limite, et `LLM_EFFORT` à « medium » (ADR-033).
- **Comportement sans clé** :
  - sans clé ElevenLabs, une note vocale reçoit « format non pris en charge » ;
  - sans clé Gemini, le wolof est répondu en français, et une note vocale en wolof reçoit « message vocal non compris » ;
  - sans clés LangFuse, rien n'est tracé.

## 9. Écarts au CDC de départ

| CDC | Prévu | Réalisé | ADR |
|---|---|---|---|
| §2.4 | Wolof seulement après validation locale | Wolof traité et répondu par Gemini sans validation | 025, 026 |
| §2.5, Q4 | Mémoire conversationnelle en question ouverte | 3 échanges de moins de 24 h | 024 |
| §2.7 | Messages standards validés | Réponses conversationnelles et recadrages générés | 026 |
| §2.1, §10.4 | STOP supprime les données | STOP supprime le profil et archive l'historique | 024 |
| §8.2 | Historique avec rétention courte | Historique sans limite, archivé | 024 |
| §7.2 | Liste des sources OMS | 4 fiches IDF ajoutées | 017 |
| §6.3 | Seuil de pertinence 0,72 | 0,50 provisoire | 020 |
| §4.1 | Embeddings OpenAI | Voyage AI | 016 |
| — | Messages écrits seulement | Notes vocales (ElevenLabs) | 025 |
| §2.1 | Réponses de 3 à 5 phrases | 2 ou 3 phrases, 60 mots au plus, style grand public | 030 |
| §8.1, §10.4, Q14, Q15 | Traces LangFuse avec contenu masqué ou service auto-hébergé | LangFuse Cloud UE, contenu en clair, numéro masqué | 029 |
| — | Un seul modèle (Haiku) | Haiku pour le français et l'anglais, Gemini pour les réponses en wolof | 026 |

## 10. Points ouverts

- Validation par le référent médical :
  - messages standards, règles et garde-fou ;
  - jeu d'évaluation ;
  - les 10 documents récents du corpus ;
  - message d'accueil.
- Interface de validation du corpus (ADR-027) :
  - lancer une fois `scripts.backfill_review_history --apply` sur le cluster Atlas ;
  - créer les comptes des validateurs (`scripts.reviewers add`) ;
  - en production, un proxy devant Next.js doit ajouter l'adresse du client en fin de `X-Forwarded-For` (l'API lit la dernière), sans quoi la limite de tentatives de connexion est commune à tous les validateurs ;
  - hébergement du front (Node) à choisir.
- Pipeline et Fly.io (ADR-028, `docs/deploiement_fly.md`) :
  - créer les deux applications Fly.io, leurs secrets et leurs jetons, les environnements GitHub et les secrets SonarQube ;
  - Redis joignable depuis Fly.io et adresses de sortie fixes pour MongoDB Atlas ;
  - héberger le worker Taskiq (décision à prendre) ;
  - premier run réel à suivre (SonarQube, GHCR, signature et déploiements non vérifiés en local) ;
  - jetons Fly.io à renouveler tous les 90 jours.
- Relecture du wolof par un locuteur : réponses de Gemini, messages standards traduits, accueil.
- `emergency_contacts` à remplir avec des numéros vérifiés ; `health_facilities` et l'orientation à construire (CDC Q7, Q8).
- Offres payantes :
  - ElevenLabs : offre Starter active depuis le 2026-12-04 (voix Ropako et Bakumba utilisables) ; vérifier que son usage commercial couvre la mise en service ;
  - Gemini, pour que les contenus ne soient pas réutilisés.
- LangFuse (ADR-029) : tracer Gemini et le script d'évaluation, ajouter les clés au worker une fois son hébergement décidé.
- Cadre légal : recensement des sous-traitants (dont LangFuse et la durée de conservation de ses traces), consentement aux notes vocales.
- Mesures à faire : latence des notes vocales (de 20 à 65 s observées le 2026-12-03), qualité de la reconnaissance du wolof par Scribe, recalibrage du seuil RAG.
- Mise en service : hébergement, tunnel permanent, surveillance.
