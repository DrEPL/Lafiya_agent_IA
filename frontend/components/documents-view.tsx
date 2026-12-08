"use client";

import { useQuery } from "@tanstack/react-query";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { DocumentFilters } from "@/components/document-filters";
import { DocumentTable } from "@/components/document-table";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { apiErrorMessage, listDocuments } from "@/lib/api";
import { filtersToQuery, parseFilters } from "@/lib/filters";
import type { DocumentFilters as Filters } from "@/lib/schemas";

/** Liste des documents : filtres portés par l'URL, ordre de relecture donné par l'API. */
export function DocumentsView() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const filters = parseFilters(new URLSearchParams(searchParams.toString()));
  const documents = useQuery({
    queryKey: ["documents", filters],
    queryFn: () => listDocuments(filters),
  });

  function changeFilters(next: Filters) {
    router.replace(`${pathname}${filtersToQuery(next)}`, { scroll: false });
  }

  return (
    <div className="flex flex-col gap-4">
      <DocumentFilters
        key={filters.q ?? ""}
        filters={filters}
        counts={documents.data?.counts}
        onChange={changeFilters}
      />
      {documents.isPending ? (
        <p className="text-muted-foreground text-sm" role="status">
          Chargement des documents...
        </p>
      ) : documents.isError ? (
        <Alert variant="destructive" role="alert">
          <AlertDescription>{apiErrorMessage(documents.error)}</AlertDescription>
        </Alert>
      ) : documents.data.items.length === 0 ? (
        <p className="text-muted-foreground text-sm">Aucun document ne correspond à ces filtres.</p>
      ) : (
        <DocumentTable documents={documents.data.items} />
      )}
    </div>
  );
}
