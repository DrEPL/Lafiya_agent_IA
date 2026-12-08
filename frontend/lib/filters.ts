// Filtres de la liste des documents, portés par l'URL (partageables, retour
// arrière du navigateur). Une valeur inconnue est ignorée.
import { type DocumentFilters, ValidationStatus } from "@/lib/schemas";

const KINDS = ["web", "pdf"] as const;
const MAX_QUERY_LENGTH = 200;

export function parseFilters(params: URLSearchParams): DocumentFilters {
  const filters: DocumentFilters = {};
  const status = ValidationStatus.safeParse(params.get("status"));
  if (status.success) filters.status = status.data;
  const language = params.get("language");
  if (language && /^[a-z]{2,8}$/.test(language)) filters.language = language;
  const kind = params.get("kind");
  if (kind && (KINDS as readonly string[]).includes(kind)) filters.kind = kind as "web" | "pdf";
  const q = params.get("q")?.trim().slice(0, MAX_QUERY_LENGTH);
  if (q) filters.q = q;
  return filters;
}

export function filtersToQuery(filters: DocumentFilters): string {
  const params = new URLSearchParams();
  for (const key of ["status", "language", "kind", "q"] as const) {
    const value = filters[key];
    if (value) params.set(key, value);
  }
  const query = params.toString();
  return query ? `?${query}` : "";
}
