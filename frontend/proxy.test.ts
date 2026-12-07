import { NextRequest } from "next/server";
import { expect, test } from "vitest";

import { config, proxy } from "@/proxy";

function request(path: string, cookie?: string): NextRequest {
  return new NextRequest(`http://localhost:3000${path}`, {
    headers: cookie ? { cookie } : {},
  });
}

test("une page sans cookie de session renvoie à la connexion", () => {
  const response = proxy(request("/documents/abc?status=pending"));

  expect(response.status).toBe(307);
  const location = new URL(response.headers.get("location") ?? "");
  expect(location.pathname).toBe("/login");
  expect(location.searchParams.get("next")).toBe("/documents/abc?status=pending");
});

test("la page de connexion et une session ouverte passent", () => {
  expect(proxy(request("/login")).headers.get("location")).toBeNull();
  expect(proxy(request("/documents", "review_session=abc")).headers.get("location")).toBeNull();
});

test("l'API et les fichiers de Next.js ne passent pas par le proxy", () => {
  const matcher = new RegExp(`^${config.matcher[0]}$`);

  expect(matcher.test("/documents")).toBe(true);
  expect(matcher.test("/api/review/auth/me")).toBe(false);
  expect(matcher.test("/_next/static/chunk.js")).toBe(false);
});
