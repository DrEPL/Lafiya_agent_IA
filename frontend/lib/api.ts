// Client de l'API de validation (ADR-027). Une seule instance axios :
// - même origine, grâce à la réécriture /api/review de next.config.ts ;
// - le cookie de session HttpOnly part tout seul ; axios recopie le cookie
//   review_csrf dans l'en-tête X-CSRF-Token des requêtes ;
// - une réponse 401 (session absente ou expirée) appelle le gestionnaire
//   enregistré par QueryProvider, qui renvoie à la connexion.
import axios, { AxiosError } from "axios";
import type { z } from "zod";

import {
  ChunkPage,
  DocumentDetail,
  type DecisionInput,
  type DocumentFilters,
  DocumentList,
  Reviewer,
} from "@/lib/schemas";

export const api = axios.create({
  baseURL: "/api/review",
  withCredentials: true,
  xsrfCookieName: "review_csrf",
  xsrfHeaderName: "X-CSRF-Token",
  timeout: 20_000,
});

const LOGIN_PATH = "/auth/login";

/**
 * Chemin interne sûr pour un retour après connexion, sinon « / ».
 * Refuse « //hote » et « /\hote », que le navigateur lit comme un autre site.
 */
export function safeNextPath(next: string | null | undefined): string {
  if (
    !next ||
    !next.startsWith("/") ||
    next.startsWith("//") ||
    next.includes("\\") ||
    /[\u0000-\u001f]/.test(next) ||
    next.startsWith("/login")
  ) {
    return "/";
  }
  return next;
}

let onUnauthorized: () => void = () => {};

/** Enregistre la réaction à une session absente ou expirée (QueryProvider, tests). */
export function setUnauthorizedHandler(handler: () => void): void {
  onUnauthorized = handler;
}

api.interceptors.response.use(undefined, (error: unknown) => {
  if (
    error instanceof AxiosError &&
    error.response?.status === 401 &&
    error.config?.url !== LOGIN_PATH
  ) {
    onUnauthorized();
  }
  return Promise.reject(error);
});

/** Message lisible d'une erreur de l'API (champ detail de FastAPI). */
export function apiErrorMessage(error: unknown): string {
  if (error instanceof AxiosError) {
    const detail: unknown = error.response?.data?.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) return "Requête refusée : données invalides.";
    if (!error.response) return "L'API de validation ne répond pas.";
    return `Erreur ${error.response.status}.`;
  }
  return "Erreur inattendue.";
}

async function parsed<T extends z.ZodType>(schema: T, request: Promise<{ data: unknown }>) {
  const { data } = await request;
  return schema.parse(data) as z.infer<T>;
}

export function login(username: string, password: string): Promise<Reviewer> {
  return parsed(Reviewer, api.post(LOGIN_PATH, { username, password }));
}

export async function logout(): Promise<void> {
  await api.post("/auth/logout");
}

export function me(): Promise<Reviewer> {
  return parsed(Reviewer, api.get("/auth/me"));
}

export function listDocuments(filters: DocumentFilters = {}): Promise<DocumentList> {
  const params = Object.fromEntries(Object.entries(filters).filter(([, value]) => value));
  return parsed(DocumentList, api.get("/documents", { params }));
}

export function getDocument(id: string): Promise<DocumentDetail> {
  return parsed(DocumentDetail, api.get(`/documents/${encodeURIComponent(id)}`));
}

export function getChunks(id: string, offset: number, limit: number): Promise<ChunkPage> {
  return parsed(
    ChunkPage,
    api.get(`/documents/${encodeURIComponent(id)}/chunks`, { params: { offset, limit } }),
  );
}

export function postDecision(id: string, decision: DecisionInput): Promise<DocumentDetail> {
  return parsed(
    DocumentDetail,
    api.post(`/documents/${encodeURIComponent(id)}/decision`, decision),
  );
}

export function postComment(
  id: string,
  comment: string,
  chunkRefs: number[] = [],
): Promise<DocumentDetail> {
  return parsed(
    DocumentDetail,
    api.post(`/documents/${encodeURIComponent(id)}/comments`, { comment, chunk_refs: chunkRefs }),
  );
}

export function resync(id: string): Promise<DocumentDetail> {
  return parsed(DocumentDetail, api.post(`/documents/${encodeURIComponent(id)}/resync`));
}
