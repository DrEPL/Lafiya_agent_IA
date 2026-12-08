// Requêtes TanStack Query de l'interface de validation, avec leurs clés.
import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { getChunks, getDocument } from "@/lib/api";

export const CHUNK_PAGE_SIZE = 20;

export const queryKeys = {
  documents: ["documents"] as const,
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
