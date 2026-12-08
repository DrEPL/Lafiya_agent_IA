import { afterEach, describe, expect, test, vi } from "vitest";
import { ZodError } from "zod";

import {
  api,
  apiErrorMessage,
  listDocuments,
  login,
  me,
  postDecision,
  safeNextPath,
  setUnauthorizedHandler,
} from "@/lib/api";
import { fakeApi, reviewer } from "@/lib/test-utils";

afterEach(() => setUnauthorizedHandler(() => {}));

describe("safeNextPath", () => {
  test.each([
    ["/documents/abc?x=1", "/documents/abc?x=1"],
    [null, "/"],
    ["", "/"],
    ["https://exemple.com", "/"],
    ["//exemple.com", "/"],
    ["/\\exemple.com", "/"],
    ["/login?next=/x", "/"],
    ["/a\nb", "/"],
  ])("%s donne %s", (next, expected) => {
    expect(safeNextPath(next)).toBe(expected);
  });
});

test("le client vise l'API réécrite et envoie le jeton anti-CSRF du cookie", () => {
  expect(api.defaults.baseURL).toBe("/api/review");
  expect(api.defaults.withCredentials).toBe(true);
  expect(api.defaults.xsrfCookieName).toBe("review_csrf");
  expect(api.defaults.xsrfHeaderName).toBe("X-CSRF-Token");
});

test("la connexion envoie l'identifiant et le mot de passe, et vérifie la réponse", async () => {
  const requests = fakeApi(() => ({ status: 200, data: reviewer }));

  const result = await login("drtest", "un-mot-de-passe");

  expect(result.display_name).toBe("Dr Test");
  expect(requests[0]).toMatchObject({
    method: "POST",
    url: "/auth/login",
    data: { username: "drtest", password: "un-mot-de-passe" },
  });
});

test("une réponse mal formée est refusée", async () => {
  fakeApi(() => ({ status: 200, data: { ...reviewer, role: "admin" } }));

  await expect(me()).rejects.toBeInstanceOf(ZodError);
});

test("une session expirée appelle le gestionnaire de 401", async () => {
  const onUnauthorized = vi.fn();
  setUnauthorizedHandler(onUnauthorized);
  fakeApi(() => ({ status: 401, data: { detail: "Session absente ou expirée." } }));

  await expect(me()).rejects.toThrow();

  expect(onUnauthorized).toHaveBeenCalledOnce();
});

test("des identifiants refusés à la connexion ne redirigent pas", async () => {
  const onUnauthorized = vi.fn();
  setUnauthorizedHandler(onUnauthorized);
  fakeApi(() => ({ status: 401, data: { detail: "Identifiant ou mot de passe incorrect." } }));

  await expect(login("drtest", "mauvais")).rejects.toThrow();

  expect(onUnauthorized).not.toHaveBeenCalled();
});

test("les filtres vides ne partent pas dans la requête", async () => {
  const requests = fakeApi(() => ({ status: 200, data: { counts: {}, items: [] } }));

  await listDocuments({ status: "pending", q: "", language: undefined });

  expect(requests[0].params).toEqual({ status: "pending" });
});

test("une décision part avec le hash lu", async () => {
  const requests = fakeApi(() => ({ status: 409, data: { detail: "Le document a changé." } }));

  const failure = postDecision("doc 1", { action: "validated", document_hash: "h1" });

  await expect(failure).rejects.toThrow();
  expect(requests[0]).toMatchObject({
    method: "POST",
    url: "/documents/doc%201/decision",
    data: { action: "validated", document_hash: "h1" },
  });
  expect(apiErrorMessage(await failure.catch((e: unknown) => e))).toBe("Le document a changé.");
});

describe("apiErrorMessage", () => {
  test("erreurs de validation de FastAPI", async () => {
    fakeApi(() => ({ status: 422, data: { detail: [{ loc: ["body"], msg: "x" }] } }));
    const error = await me().catch((e: unknown) => e);

    expect(apiErrorMessage(error)).toBe("Requête refusée : données invalides.");
  });

  test("erreur inattendue", () => {
    expect(apiErrorMessage(new Error("x"))).toBe("Erreur inattendue.");
  });
});
