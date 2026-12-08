import type { Metadata } from "next";
import { Suspense } from "react";

import { DocumentView } from "@/components/document-view";

export const metadata: Metadata = { title: "Document, validation du corpus Lafiya" };

export default function DocumentPage() {
  return (
    <main className="mx-auto flex w-full max-w-5xl flex-1 flex-col gap-6 px-6 py-8">
      {/* Identifiant connu seulement à la requête (useParams) : rendu sous Suspense */}
      <Suspense fallback={null}>
        <DocumentView />
      </Suspense>
    </main>
  );
}
