// Libellés français et formats communs de l'interface de validation.
import type { IndexSync, ReviewAction, ReviewerRole, ValidationStatus } from "@/lib/schemas";

export const STATUS_LABELS: Record<ValidationStatus, string> = {
  pending: "En attente",
  changes_requested: "Correction demandée",
  validated: "Validé",
  rejected: "Rejeté",
};

// Ordre d'affichage des statuts : ce qui attend une décision d'abord
export const STATUS_ORDER: ValidationStatus[] = [
  "pending",
  "changes_requested",
  "validated",
  "rejected",
];

export const ROLE_LABELS: Record<ReviewerRole, string> = {
  medical_referent: "Référent médical",
  project_lead: "Responsable du projet",
};

export const ACTION_LABELS: Record<ReviewAction, string> = {
  validated: "Validé",
  rejected: "Rejeté",
  changes_requested: "Correction demandée",
  commented: "Commentaire",
  reset_by_ingestion: "Remis en attente par l'ingestion",
};

export const INDEX_SYNC_LABELS: Record<IndexSync, string> = {
  ok: "Recopié dans Qdrant",
  pending: "Recopie en cours",
  failed: "Recopie dans Qdrant en échec",
};

export const KIND_LABELS = { web: "Fiche Web", pdf: "Guide PDF" } as const;

export const LANGUAGE_LABELS: Record<string, string> = {
  fr: "Français",
  en: "Anglais",
  wo: "Wolof",
};

export function languageLabel(code: string): string {
  return LANGUAGE_LABELS[code] ?? code;
}

/**
 * Date lisible en français. Une date sans fuseau vient de MongoDB, qui stocke
 * en UTC : elle est lue comme UTC.
 */
export function formatDate(iso: string | null | undefined, timeZone?: string): string {
  if (!iso) return "";
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/.test(iso);
  const date = new Date(hasZone ? iso : `${iso}Z`);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat("fr-FR", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone,
  }).format(date);
}
