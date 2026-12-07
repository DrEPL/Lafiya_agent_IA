# Lafiya, front de validation du corpus

Interface du référent médical pour relire et valider les documents du corpus RAG de Lafiya (ADR-027). Elle parle à l'API FastAPI de validation (`app.review_main`) par une réécriture de `/api/review` : le navigateur ne voit qu'une origine.

## Stack

- Next.js 16 (App Router, TypeScript), Tailwind CSS v4, composants shadcn/ui (Radix) ;
- axios, TanStack Query et zod pour les appels à l'API ;
- Vitest et Testing Library pour les tests.

Node 22 ou plus, npm.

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
