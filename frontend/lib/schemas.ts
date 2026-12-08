// Schémas des réponses de l'API de validation, alignés sur app/api/review_schemas.py
// (ADR-027). Chaque réponse est vérifiée à la réception : un écart de format
// échoue tout de suite au lieu d'afficher des données fausses.
import { z } from "zod";

export const validationStatuses = ["pending", "validated", "rejected", "changes_requested"] as const;
export const ValidationStatus = z.enum(validationStatuses);
export type ValidationStatus = z.infer<typeof ValidationStatus>;

export const ReviewerRole = z.enum(["medical_referent", "project_lead"]);
export type ReviewerRole = z.infer<typeof ReviewerRole>;

export const IndexSync = z.enum(["ok", "pending", "failed"]);
export type IndexSync = z.infer<typeof IndexSync>;

export const ReviewAction = z.enum([
  "validated",
  "rejected",
  "changes_requested",
  "commented",
  "reset_by_ingestion",
]);
export type ReviewAction = z.infer<typeof ReviewAction>;

export const DecisionAction = z.enum(["validated", "rejected", "changes_requested"]);
export type DecisionAction = z.infer<typeof DecisionAction>;

// Dates ISO renvoyées par FastAPI, avec ou sans fuseau selon MongoDB
const DateTime = z.string();

export const Reviewer = z.object({
  id: z.string(),
  username: z.string().nullable(),
  display_name: z.string(),
  role: ReviewerRole,
  can_decide: z.boolean(),
});
export type Reviewer = z.infer<typeof Reviewer>;

export const DocumentSummary = z.object({
  id: z.string(),
  title: z.string(),
  source_url: z.string(),
  kind: z.enum(["web", "pdf"]),
  language: z.string(),
  status: ValidationStatus,
  chunk_count: z.number().int(),
  ingested_at: DateTime,
  validated_at: DateTime.nullable(),
  validated_by_name: z.string().nullable(),
  validated_by_role: ReviewerRole.nullable(),
  needs_referent_review: z.boolean(),
  content_changed: z.boolean(),
  index_sync: IndexSync,
});
export type DocumentSummary = z.infer<typeof DocumentSummary>;

export const DocumentList = z.object({
  counts: z.record(z.string(), z.number().int()),
  items: z.array(DocumentSummary),
});
export type DocumentList = z.infer<typeof DocumentList>;

export const ReviewEntry = z.object({
  id: z.string(),
  action: ReviewAction,
  from_status: ValidationStatus.nullable(),
  to_status: ValidationStatus,
  document_hash: z.string(),
  reviewer_name: z.string().nullable(),
  reviewer_role: ReviewerRole.nullable(),
  comment: z.string().nullable(),
  chunk_refs: z.array(z.number().int()),
  created_at: DateTime,
});
export type ReviewEntry = z.infer<typeof ReviewEntry>;

export const DocumentDetail = DocumentSummary.extend({
  publication_date: DateTime.nullable(),
  license: z.string().nullable(),
  document_hash: z.string(),
  reviewed_hash: z.string().nullable(),
  last_comment: z.string().nullable(),
  history: z.array(ReviewEntry),
});
export type DocumentDetail = z.infer<typeof DocumentDetail>;

export const Chunk = z.object({
  chunk_index: z.number().int(),
  text: z.string(),
  token_count: z.number().int().nullable(),
});
export type Chunk = z.infer<typeof Chunk>;

export const ChunkPage = z.object({
  total: z.number().int(),
  offset: z.number().int(),
  limit: z.number().int(),
  items: z.array(Chunk),
});
export type ChunkPage = z.infer<typeof ChunkPage>;

// Formulaires
export const MAX_COMMENT_LENGTH = 4000;

export const LoginForm = z.object({
  username: z.string().trim().min(1, "Saisissez votre identifiant.").max(100),
  // Le mot de passe est envoyé tel quel : un espace peut en faire partie
  password: z.string().min(1, "Saisissez votre mot de passe.").max(200),
});
export type LoginForm = z.infer<typeof LoginForm>;

// Un rejet ou une demande de correction doit dire pourquoi (règle de l'API)
export const COMMENT_REQUIRED: readonly DecisionAction[] = ["rejected", "changes_requested"];

export const DecisionForm = z
  .object({
    action: DecisionAction,
    comment: z.string().trim().max(MAX_COMMENT_LENGTH, "Commentaire trop long."),
  })
  .refine((form) => !COMMENT_REQUIRED.includes(form.action) || form.comment.length > 0, {
    message: "Un commentaire est obligatoire pour un rejet ou une demande de correction.",
    path: ["comment"],
  });
export type DecisionForm = z.infer<typeof DecisionForm>;

export const CommentForm = z.object({
  comment: z
    .string()
    .trim()
    .min(1, "Le commentaire est vide.")
    .max(MAX_COMMENT_LENGTH, "Commentaire trop long."),
});

export interface DocumentFilters {
  status?: ValidationStatus;
  language?: string;
  kind?: "web" | "pdf";
  q?: string;
}

export interface DecisionInput {
  action: DecisionAction;
  document_hash: string;
  comment?: string;
  chunk_refs?: number[];
}
