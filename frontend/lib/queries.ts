// Requêtes TanStack Query de l'interface de validation, avec leurs clés.
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  getChunks,
  getDocument,
  listDocuments,
  postComment,
  postDecision,
  resync,
} from "@/lib/api";
import type { DecisionInput, DocumentDetail, DocumentSummary } from "@/lib/schemas";

export const CHUNK_PAGE_SIZE = 20;

export const queryKeys = {
  documents: ["documents"] as const,
  // Même clé que la liste sans filtre (DocumentsView) : un seul appel
  allDocuments: ["documents", {}] as const,
  document: (id: string) => ["document", id] as const,
  chunks: (id: string, offset: number) => ["chunks", id, offset] as const,
};

export function useDocument(id: string) {
  return useQuery({ queryKey: queryKeys.document(id), queryFn: () => getDocument(id) });
}

/** Une page d'extraits ; la page précédente reste affichée pendant le chargement. */
export function useChunks(id: string, offset: number) {
  return useQuery({
    queryKey: queryKeys.chunks(id, offset),
    queryFn: () => getChunks(id, offset, CHUNK_PAGE_SIZE),
    placeholderData: keepPreviousData,
    staleTime: 5 * 60_000, // le texte ne change qu'à l'ingestion
  });
}

/** Le document renvoyé par l'API remplace la fiche ; la liste est à recharger. */
function useDocumentMutation<TVariables>(
  id: string,
  mutationFn: (variables: TVariables) => Promise<DocumentDetail>,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn,
    onSuccess: (document) => {
      queryClient.setQueryData(queryKeys.document(id), document);
      void queryClient.invalidateQueries({ queryKey: queryKeys.documents });
    },
  });
}

export function useDecision(id: string) {
  return useDocumentMutation(id, (decision: DecisionInput) => postDecision(id, decision));
}

export function useComment(id: string) {
  return useDocumentMutation(id, ({ comment, chunkRefs }: { comment: string; chunkRefs: number[] }) =>
    postComment(id, comment, chunkRefs),
  );
}

export function useResync(id: string) {
  return useDocumentMutation(id, () => resync(id));
}

/** Document qui attend encore une relecture, dans l'ordre de l'API. */
export function needsReview(document: DocumentSummary): boolean {
  return (
    document.status === "pending" ||
    document.status === "changes_requested" ||
    document.needs_referent_review
  );
}

/** Prochain document à relire après `currentId`, ou null s'il n'en reste pas. */
export function useNextToReview(currentId: string, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.allDocuments,
    queryFn: () => listDocuments({}),
    enabled,
    select: (list) => list.items.find((d) => d.id !== currentId && needsReview(d)) ?? null,
  });
}
