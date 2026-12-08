import type { Metadata } from "next";
import { Suspense } from "react";

import { DocumentsView } from "@/components/documents-view";

export const metadata: Metadata = { title: "Documents, validation du corpus Lafiya" };

export default function DocumentsPage() {
  return (
    <main className="mx-auto flex w-full max-w-5xl flex-1 flex-col gap-4 px-6 py-8">
      <div>
        <h1 className="font-heading text-2xl font-semibold">Documents du corpus</h1>
        <p className="text-muted-foreground text-sm">
          Seuls les documents validés servent aux réponses de Lafiya. Les documents à relire
          sont en tête de liste.
        </p>
      </div>
      {/* Filtres lus dans l'URL (useSearchParams) : rendu côté navigateur sous Suspense */}
      <Suspense fallback={null}>
        <DocumentsView />
      </Suspense>
    </main>
  );
}
