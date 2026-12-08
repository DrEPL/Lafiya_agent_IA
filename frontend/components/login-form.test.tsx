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
    username: screen.getByLabelText("Identifiant"),
    password: screen.getByLabelText("Mot de passe") as HTMLInputElement,
    submit: screen.getByRole("button", { name: "Se connecter" }),
  };
}

test("le mot de passe est masqué et l'identifiant proposé par le navigateur", () => {
  const { username, password } = renderForm();

  expect(password.type).toBe("password");
  expect(password.autocomplete).toBe("current-password");
  expect(username.getAttribute("autocomplete")).toBe("username");
});

test.each([
  ["", "un-mot-de-passe", "Saisissez votre identifiant."],
  ["drtest", "", "Saisissez votre mot de passe."],
])("un champ vide est refusé sans appeler l'API", async (login, pass, message) => {
  const requests = fakeApi(() => ({ status: 200, data: reviewer }));
  const { username, password, submit } = renderForm();

  if (login) await userEvent.type(username, login);
  if (pass) await userEvent.type(password, pass);
  await userEvent.click(submit);

  expect(screen.getByRole("alert").textContent).toContain(message);
  expect(requests).toHaveLength(0);
});

test("la connexion réussie ramène à la page demandée", async () => {
  search = new URLSearchParams({ next: "/documents/abc" });
  const requests = fakeApi(() => ({ status: 200, data: reviewer }));
  const { username, password, submit } = renderForm();

  await userEvent.type(username, "  drtest  ");
  await userEvent.type(password, " mot de passe ");
  await userEvent.click(submit);

  await waitFor(() => expect(replace).toHaveBeenCalledWith("/documents/abc"));
  // Identifiant nettoyé, mot de passe envoyé tel quel
  expect(requests[0].data).toEqual({ username: "drtest", password: " mot de passe " });
});

test("un paramètre next vers un autre site est ignoré", async () => {
  search = new URLSearchParams({ next: "//exemple.com" });
  fakeApi(() => ({ status: 200, data: reviewer }));
  const { username, password, submit } = renderForm();

  await userEvent.type(username, "drtest");
  await userEvent.type(password, "un-mot-de-passe");
  await userEvent.click(submit);

  await waitFor(() => expect(replace).toHaveBeenCalledWith("/"));
});

test.each([
  [401, "Identifiant ou mot de passe incorrect."],
  [429, "Trop de tentatives : réessayez dans 15 minutes."],
])("un refus %i affiche le message de l'API et vide le mot de passe", async (status, detail) => {
  fakeApi(() => ({ status, data: { detail } }));
  const { username, password, submit } = renderForm();

  await userEvent.type(username, "drtest");
  await userEvent.type(password, "mauvais-mot-de-passe");
  await userEvent.click(submit);

  expect((await screen.findByRole("alert")).textContent).toContain(detail);
  expect(password.value).toBe("");
  expect((screen.getByLabelText("Identifiant") as HTMLInputElement).value).toBe("drtest");
  expect(replace).not.toHaveBeenCalled();
});
