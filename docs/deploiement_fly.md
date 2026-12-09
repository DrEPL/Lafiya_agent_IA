# Mise en place de Fly.io pour le déploiement de l'API

À faire une seule fois, par le responsable du projet. Les commandes se lancent dans PowerShell, depuis le dossier du projet ; `flyctl` tourne dans son conteneur officiel, rien n'est installé sur Windows.

Ce que l'on crée :

| Élément | Nom | Rôle |
|---|---|---|
| Application de préproduction | `lafiya-api-staging` (`fly.staging.toml`) | testée par le pipeline à chaque push |
| Application de production | `lafiya-api` (`fly.toml`) | déployée après ton approbation |
| Secrets de chaque application | `MONGODB_URI`, `REDIS_URL`… | lus par l'API au démarrage |
| Jetons de déploiement | un par application | rangés dans l'environnement GitHub qui l'utilise |

Le pipeline publie l'image signée dans le registre privé du dépôt GitHub (GHCR), vérifie sa signature, la copie dans le registre de l'application Fly.io, puis la déploie.

## 0. Préparer `flyctl` en conteneur

Crée d'abord un compte sur https://fly.io (une carte bancaire est demandée).

À refaire dans chaque nouvelle fenêtre PowerShell, depuis le dossier du projet :

```powershell
function Invoke-Fly { docker run --rm -i -e HOME=/root -v fly-config:/root/.fly -v "${PWD}:/w" -w /w flyio/flyctl:v0.5.28 @args }
```

Connexion, une seule fois. La commande affiche une adresse : ouvre-la dans ton navigateur et accepte ; la commande se termine d'elle-même.

```powershell
docker run --rm -it -e HOME=/root -v fly-config:/root/.fly flyio/flyctl:v0.5.28 auth login
```

Le volume Docker `fly-config` garde ta connexion, qui donne accès à tout ton compte Fly.io : supprime-le quand la mise en place est finie (étape 7).

## 1. Créer les deux applications

Les noms sont uniques sur tout Fly.io. Si l'un est pris, choisis-en un autre et reporte-le sur la ligne `app = "…"` de `fly.toml` ou `fly.staging.toml` : le pipeline lit le nom dans ces fichiers.

```powershell
Invoke-Fly apps create lafiya-api-staging --org personal
```
```powershell
Invoke-Fly apps create lafiya-api --org personal
```

Vérifie les deux configurations :

```powershell
Invoke-Fly config validate --strict --config fly.staging.toml
```
```powershell
Invoke-Fly config validate --strict --config fly.toml
```

## 2. Renseigner les secrets

Une valeur par secret et par application. La commande te demande chaque valeur sans l'afficher : elle ne reste ni à l'écran ni dans l'historique PowerShell. Une valeur laissée vide est sautée. `--stage` enregistre les secrets sans redémarrer l'application, puisqu'elle n'est pas encore déployée.

La préproduction a son propre `USER_HASH_SECRET` (`python -c "import secrets; print(secrets.token_urlsafe(32))"`) et, si possible, son propre numéro WhatsApp de test. Sa base MongoDB est séparée par `MONGODB_DB` (`lafiya_staging`, dans `fly.staging.toml`).

```powershell
$SECRETS = "MONGODB_URI", "REDIS_URL", "QDRANT_URL", "QDRANT_API_KEY", "USER_HASH_SECRET", "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_APP_SECRET", "WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY", "ELEVENLABS_API_KEY", "GEMINI_API_KEY"
```

Préproduction, puis la même commande avec `$APP = "lafiya-api"` pour la production :

```powershell
$APP = "lafiya-api-staging"; foreach ($name in $SECRETS) { $secure = Read-Host -AsSecureString "$APP $name"; $value = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)); if ($value) { Invoke-Fly secrets set "$name=$value" --stage --app $APP | Out-Null }; Remove-Variable value }
```

Contrôle des noms enregistrés (les valeurs ne s'affichent jamais) :

```powershell
Invoke-Fly secrets list --app lafiya-api-staging
```

## 3. Créer les jetons de déploiement

Un jeton par application, limité à cette application et valable 90 jours. Copie toute la sortie, préfixe `FlyV1` compris.

```powershell
Invoke-Fly tokens create deploy --app lafiya-api-staging --name github-actions --expiry 2160h
```
```powershell
Invoke-Fly tokens create deploy --app lafiya-api --name github-actions --expiry 2160h
```

À renouveler avant l'échéance : même commande, puis remplacer le secret dans GitHub.

## 4. Renseigner GitHub

Le dépôt étant public, les environnements, leurs secrets et l'approbation obligatoire sont disponibles avec l'offre gratuite de GitHub (un dépôt privé demanderait une offre payante). Seuls les administrateurs du dépôt voient ces pages.

**SonarQube** : sur SonarQube Cloud (https://sonarcloud.io, gratuit pour un dépôt public), connecte-toi avec GitHub, importe le dépôt et donne au projet la clé `lafiya-agent-ia` (celle de `sonar-project.properties`, où il faut aussi décommenter `sonar.organization` avec le nom de ton organisation SonarQube Cloud). Désactive l'« analyse automatique » du projet : c'est le pipeline qui analyse. Puis, dans My Account, Security, génère un jeton.

**Secrets du dépôt** : sur la page du dépôt, Settings, puis dans le menu de gauche Secrets and variables, Actions, onglet Secrets, bouton New repository secret :

| Name | Secret |
|---|---|
| `SONAR_TOKEN` | le jeton SonarQube |
| `SONAR_HOST_URL` | `https://sonarcloud.io` (ou l'adresse de ton SonarQube Server) |

**Environnements** : Settings, Environments, bouton New environment.
- `staging` : dans la page de l'environnement, section Environment secrets, Add environment secret : `FLY_API_TOKEN` = jeton de `lafiya-api-staging` (étape 3).
- `production` :
  - Required reviewers coché, avec ton compte, puis Save protection rules : chaque mise en production attend ton clic sur « Approve and deploy » dans l'onglet Actions ;
  - Deployment branches and tags : Selected branches and tags, règle `main` ;
  - Environment secrets : `FLY_API_TOKEN` = jeton de `lafiya-api` (étape 3).

Un secret d'environnement n'est remis qu'au job qui déclare cet environnement, et pour `production` seulement après ton approbation.

**Variable du dépôt**, en dernier, quand les applications Fly.io, leurs secrets, Redis et l'accès à Atlas sont prêts : Secrets and variables, Actions, onglet Variables, New repository variable : `FLY_DEPLOY` = `true`. Sans elle, le pipeline teste et publie l'image, sans déployer.

Le pipeline ne se déclenche que sur un push sur `main`, jamais sur une pull request venue d'un fork : ces secrets ne sont pas exposés aux contributions extérieures.

## 5. Redis (Upstash) et Qdrant de production

**Redis** : une base Upstash **par application**. La préproduction et la production utilisent la même file Taskiq (`TASKIQ_QUEUE_NAME`) : avec une base commune, la préproduction consommerait les messages de la production.
- Création, au choix :
  - par Fly.io, facturé par Fly.io ; l'adresse n'est joignable que depuis tes applications Fly.io. La commande affiche l'adresse de connexion (`redis://default:…`) à la fin :

    ```powershell
    Invoke-Fly redis create --org personal --name lafiya-redis-prod --region cdg --disable-eviction --enable-prodpack=false --no-replicas
    ```
    Même commande avec `--name lafiya-redis-staging` pour la préproduction.
  - sur https://console.upstash.com : base en Europe (Francfort ou Irlande), joignable depuis Internet avec son mot de passe.
- Laisser l'éviction **désactivée** : comme `noeviction` en local, aucune tâche en file ni clé de déduplication ne doit être effacée faute de place.
- L'adresse fournie (`redis://…` par Fly.io, `rediss://…` chiffrée par Upstash) va dans le secret `REDIS_URL` de l'application ; rien ne change dans le code. En local, `.env` garde `redis://localhost:6379/0`.
- Coût : le worker interroge la file toutes les 2 secondes même sans message (`XREADGROUP` bloquant), soit environ 1,3 million de commandes par mois et par worker. À comparer entre l'offre à l'usage et une offre à prix fixe.

**Qdrant** : l'application choisit son Qdrant ainsi : `QDRANT_LOCAL_URL` s'il est renseigné, sinon `QDRANT_URL` avec `QDRANT_API_KEY`.
- Sur Fly.io : `QDRANT_URL` et `QDRANT_API_KEY` = ceux du cluster de production, et **jamais** `QDRANT_LOCAL_URL`. La préproduction peut pointer vers ton cluster de développement.
- En local : `.env` garde `QDRANT_LOCAL_URL`, qui l'emporte sur `QDRANT_URL`.
- Clé de l'API : l'API et le worker ne font que lire. Si Qdrant Cloud le permet sur ton cluster, crée une clé en lecture seule pour Fly.io et garde la clé en écriture pour l'ingestion.
- Le cluster de production doit contenir le corpus : lancer l'ingestion contre lui, depuis ton poste. Comme `QDRANT_LOCAL_URL` de `.env` l'emporte, mets cette ligne en commentaire le temps de l'ingestion, avec dans `.env` l'URL et la clé en écriture du cluster de production, puis rétablis-la. L'ingestion se termine par la réconciliation des statuts (`scripts.sync_statuses`) : seuls les documents validés seront servis.

**MongoDB Atlas** : pour garder une liste d'accès stricte, donne à chaque application des adresses de sortie fixes, puis ajoute l'IPv4 affichée dans Atlas (Network Access) :

```powershell
Invoke-Fly ips allocate-egress --app lafiya-api --region cdg --yes
```
Même commande avec `--app lafiya-api-staging`. Les nouvelles adresses s'appliquent en 5 à 10 minutes.

## 6. Revenir à une version précédente

Chaque image déployée reste dans le registre de l'application, sous le tag `sha-<12 premiers caractères du commit>` :

```powershell
Invoke-Fly deploy --config fly.toml --image registry.fly.io/lafiya-api:sha-XXXXXXXXXXXX
```

## 7. Fermer la session `flyctl`

```powershell
Invoke-Fly auth logout
```
```powershell
docker volume rm fly-config
```

## Le worker Taskiq

Contrairement à Cloud Run, une machine Fly.io garde son CPU entre les requêtes : le worker peut y tourner tel quel, avec la même image et une autre commande (groupe de processus `worker` dans `fly.toml`). Ce n'est pas encore configuré : décision à prendre (ADR à venir).
