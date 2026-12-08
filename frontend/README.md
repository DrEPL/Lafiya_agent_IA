# Lafiya, front de validation du corpus

Interface du référent médical pour relire et valider les documents du corpus RAG de Lafiya (ADR-027). Elle parle à l'API FastAPI de validation (`app.review_main`) par une réécriture de `/api/review` : le navigateur ne voit qu'une origine.

## Stack

- Next.js 16 (App Router, TypeScript), Tailwind CSS v4, composants shadcn/ui (Radix) ;
- axios, TanStack Query et zod pour les appels à l'API ;
- Vitest et Testing Library pour les tests.

Node 22 ou plus, npm.

## Organisation

- `lib/api.ts` : client axios unique (`/api/review`, cookie de session, jeton anti-CSRF recopié depuis `review_csrf`) ; une réponse 401 renvoie à la connexion.
- `lib/schemas.ts` : schémas zod alignés sur `app/api/review_schemas.py` ; chaque réponse est vérifiée à la réception.
- `components/query-provider.tsx` : TanStack Query (pas de nouvel essai sur une erreur 4xx) et réaction aux sessions expirées.
- `proxy.ts` : renvoie vers `/login` une page demandée sans cookie de session ; l'API reste seule juge de l'accès.
- `app/login` : connexion par identifiant et mot de passe ; retour à la page demandée (paramètre `next`, limité aux chemins internes).
- `app/documents` : liste des documents dans l'ordre de relecture donné par l'API, compteurs par statut, filtres portés par l'URL (`status`, `language`, `kind`, `q`), alertes « à relire par le référent », « contenu modifié » et « recopie Qdrant en échec ». L'accueil `/` y renvoie.
- `app/documents/[id]` : fiche d'un document (informations, lien vers la source, historique du plus récent au plus ancien, extraits par pages de 20 à cocher pour les citer). Les extraits sont numérotés à partir de 1 ; l'API les compte à partir de 0.
- Décision sur la fiche (`components/decision-panel.tsx`) : Valider, Demander une correction, Rejeter, avec confirmation qui rappelle l'effet sur les réponses de Lafiya ; commentaire obligatoire pour un rejet ou une correction ; « Commenter sans décider » ; extraits cochés joints. La décision porte le `document_hash` lu : si le contenu a changé, l'API répond 409 et le panneau propose de recharger. Ensuite, la fiche et la liste se mettent à jour et un lien mène au document suivant à relire.
- `components/sync-alert.tsx` : alerte quand la recopie du statut dans Qdrant a échoué, avec « Réessayer ».
- `lib/queries.ts` : requêtes et mutations TanStack Query, et leurs clés.
- `lib/labels.ts` : libellés français et format des dates (une date sans fuseau, venue de MongoDB, est lue en UTC).

## Démarrage en développement

1. Lancer l'API de validation depuis la racine du dépôt (voir le README principal), sur le port 8001.
2. Dans ce dossier :
   ```powershell
   npm install
   ```
   ```powershell
   npm run dev
   ```
3. Pour une autre adresse d'API, copier `.env.example` en `.env.local` et changer `REVIEW_API_URL`. La réécriture est figée par `next build` : rebâtir après un changement.

Avec Cache Components (Next.js 16), un composant client qui lit l'URL (`useParams`, `useSearchParams`, `usePathname`) doit être placé sous `Suspense`, sans quoi `next build` échoue sur les routes dynamiques. Les tests Vitest ne le voient pas : lancer `npm run build`.

## Contrôles

```powershell
npm run typecheck
```
```powershell
npm run lint
```
```powershell
npm test
```
```powershell
npm run build
```
