import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { makeQueryClient } from "@/components/query-provider";
import { SessionBar } from "@/components/session-bar";
import { fakeApi, reviewer } from "@/lib/test-utils";

const replace = vi.fn();
let pathname = "/";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace, push: vi.fn() }),
  usePathname: () => pathname,
}));

beforeEach(() => {
  replace.mockReset();
  pathname = "/";
});
afterEach(cleanup);

function renderBar() {
  render(
    <QueryClientProvider client={makeQueryClient()}>
      <SessionBar />
    </QueryClientProvider>,
  );
}

test("affiche le validateur connecté et son rôle", async () => {
  fakeApi(() => ({ status: 200, data: { ...reviewer, role: "project_lead" } }));

  renderBar();

  expect(await screen.findByText("Dr Test")).toBeTruthy();
  expect(screen.getByText(/Responsable du projet/)).toBeTruthy();
});

test("rien sur la page de connexion, sans appel à l'API", () => {
  pathname = "/login";
  const requests = fakeApi(() => ({ status: 200, data: reviewer }));

  renderBar();

  expect(screen.queryByRole("banner")).toBeNull();
  expect(requests).toHaveLength(0);
});

test("la déconnexion ferme la session sans redemander le validateur", async () => {
  const requests = fakeApi((config) =>
    config.url === "/auth/logout" ? { status: 204 } : { status: 200, data: reviewer },
  );
  renderBar();

  await userEvent.click(await screen.findByRole("button", { name: "Se déconnecter" }));

  await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
  expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
    "GET /auth/me",
    "POST /auth/logout",
  ]);
});
