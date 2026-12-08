"use client";

import { useState } from "react";

import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { apiErrorMessage } from "@/lib/api";
import { CHUNK_PAGE_SIZE, useChunks } from "@/lib/queries";

/** Numéro d'extrait montré au validateur : chunk_index compte à partir de 0. */
export function chunkNumber(chunkIndex: number): number {
  return chunkIndex + 1;
}

/**
 * Extraits du document dans l'ordre du texte, par pages. Chaque extrait peut
 * être coché pour être cité dans un commentaire ou une décision.
 */
export function ChunkList({
  documentId,
  selected,
  onToggle,
}: {
  documentId: string;
  selected: number[];
  onToggle: (chunkIndex: number) => void;
}) {
  const [offset, setOffset] = useState(0);
  const chunks = useChunks(documentId, offset);

  if (chunks.isPending) {
    return (
      <p className="text-muted-foreground text-sm" role="status">
        Chargement des extraits...
      </p>
    );
  }
  if (chunks.isError) {
    return (
      <Alert variant="destructive" role="alert">
        <AlertDescription>{apiErrorMessage(chunks.error)}</AlertDescription>
      </Alert>
    );
  }

  const { total, items } = chunks.data;
  if (total === 0) {
    return <p className="text-muted-foreground text-sm">Aucun extrait indexé pour ce document.</p>;
  }
  const first = offset + 1;
  const last = Math.min(offset + CHUNK_PAGE_SIZE, total);

  const pager = (
    <div className="flex items-center justify-between gap-2 text-sm">
      <span className="text-muted-foreground tabular-nums">
        Extraits {first} à {last} sur {total}
      </span>
      <div className="flex gap-2">
        <Button
          variant="outline"
          size="sm"
          disabled={offset === 0 || chunks.isFetching}
          onClick={() => setOffset(Math.max(0, offset - CHUNK_PAGE_SIZE))}
        >
          Précédents
        </Button>
        <Button
          variant="outline"
          size="sm"
          disabled={last >= total || chunks.isFetching}
          onClick={() => setOffset(offset + CHUNK_PAGE_SIZE)}
        >
          Suivants
        </Button>
      </div>
    </div>
  );

  return (
    <div className="flex flex-col gap-3">
      {pager}
      <ol className="flex flex-col gap-3" aria-busy={chunks.isFetching}>
        {items.map((chunk) => {
          const number = chunkNumber(chunk.chunk_index);
          const checked = selected.includes(chunk.chunk_index);
          return (
            <li
              key={chunk.chunk_index}
              className={`rounded-lg border p-3 ${checked ? "border-primary bg-muted/40" : ""}`}
            >
              <div className="mb-2 flex items-center justify-between gap-2">
                <span className="font-medium text-sm">Extrait {number}</span>
                <label className="flex items-center gap-2 text-muted-foreground text-xs">
                  <input
                    type="checkbox"
                    className="size-4 accent-primary"
                    checked={checked}
                    onChange={() => onToggle(chunk.chunk_index)}
                  />
                  Citer
                </label>
              </div>
              {/* Texte affiché tel quel, jamais interprété comme du HTML */}
              <p className="whitespace-pre-wrap text-sm leading-relaxed">{chunk.text}</p>
            </li>
          );
        })}
      </ol>
      {pager}
    </div>
  );
}
