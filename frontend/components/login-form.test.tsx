import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { LoginForm } from "@/components/login-form";
import { makeQueryClient } from "@/components/query-provider";
import { fakeApi, reviewer } from "@/lib/test-utils";

const replace = vi.fn();
let search = new URLSearchParams();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace, push: vi.fn() }),
  useSearchParams: () => search,
}));

beforeEach(() => {
  replace.mockReset();
  search = new URLSearchParams();
});
afterEach(cleanup);

function renderForm() {
  render(
    <QueryClientProvider client={makeQueryClient()}>
      <LoginForm />
    </QueryClientProvider>,
  );
  return {
    key: screen.getByLabelText("Clé d'accès"),
    submit: screen.getByRole("button", { name: "Se connecter" }),
  };
}

test("une clé vide est refusée sans appeler l'API", async () => {
  const requests = fakeApi(() => ({ status: 200, data: reviewer }));
  const { submit } = renderForm();

  await userEvent.click(submit);

  expect(screen.getByRole("alert").textContent).toContain("Saisissez votre clé d'accès.");
  expect(requests).toHaveLength(0);
});

test("la connexion réussie ramène à la page demandée", async () => {
  search = new URLSearchParams({ next: "/documents/abc" });
  const requests = fakeApi(() => ({ status: 200, data: reviewer }));
  const { key, submit } = renderForm();

  await userEvent.type(key, "  ma-cle  ");
  await userEvent.click(submit);

  await waitFor(() => expect(replace).toHaveBeenCalledWith("/documents/abc"));
  expect(requests[0].data).toEqual({ key: "ma-cle" });
});

test("un paramètre next vers un autre site est ignoré", async () => {
  search = new URLSearchParams({ next: "//exemple.com" });
  fakeApi(() => ({ status: 200, data: reviewer }));
  const { key, submit } = renderForm();

  await userEvent.type(key, "ma-cle");
  await userEvent.click(submit);

  await waitFor(() => expect(replace).toHaveBeenCalledWith("/"));
});

test.each([
  [401, "Clé d'accès invalide."],
  [429, "Trop de tentatives : réessayez dans 15 minutes."],
])("un refus %i affiche le message de l'API", async (status, detail) => {
  fakeApi(() => ({ status, data: { detail } }));
  const { key, submit } = renderForm();

  await userEvent.type(key, "mauvaise");
  await userEvent.click(submit);

  expect((await screen.findByRole("alert")).textContent).toContain(detail);
  expect(replace).not.toHaveBeenCalled();
});
