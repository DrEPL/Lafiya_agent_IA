"use client";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { apiErrorMessage } from "@/lib/api";
import { useResync } from "@/lib/queries";
import type { DocumentDetail } from "@/lib/schemas";

/**
 * Alerte quand la recopie du statut dans Qdrant a échoué : la décision est
 * enregistrée, mais le RAG ne la suit pas encore. « Réessayer » relance la recopie.
 */
export function SyncAlert({ document }: { document: DocumentDetail }) {
  const retry = useResync(document.id);
  if (document.index_sync !== "failed") return null;

  const consequence =
    document.status === "validated"
      ? "Le document validé ne sert pas encore aux réponses de Lafiya."
      : "Le document peut encore servir aux réponses de Lafiya.";

  return (
    <Alert variant="destructive" role="alert">
      <AlertTitle>La recopie du statut dans Qdrant a échoué</AlertTitle>
      <AlertDescription className="flex flex-col gap-2">
        <span>
          La décision est enregistrée. {consequence} La réconciliation de la prochaine
          ingestion la recopiera aussi.
        </span>
        {retry.isError ? <span>{apiErrorMessage(retry.error)}</span> : null}
        <Button
          size="sm"
          variant="outline"
          className="w-fit"
          disabled={retry.isPending}
          onClick={() => retry.mutate(undefined)}
        >
          {retry.isPending ? "Nouvelle tentative..." : "Réessayer"}
        </Button>
      </AlertDescription>
    </Alert>
  );
}
