import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { DocumentsView } from "@/components/documents-view";
import { makeQueryClient } from "@/components/query-provider";
import type { DocumentSummary } from "@/lib/schemas";
import { fakeApi } from "@/lib/test-utils";

const replace = vi.fn();
let search = new URLSearchParams();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace, push: vi.fn() }),
  usePathname: () => "/documents",
  useSearchParams: () => search,
}));

beforeEach(() => {
  replace.mockReset();
  search = new URLSearchParams();
});
afterEach(cleanup);

function summary(fields: Partial<DocumentSummary>): DocumentSummary {
  return {
    id: "d1",
    title: "Guide",
    source_url: "https://iris.who.int/handle/10665/1",
    kind: "pdf",
    language: "fr",
    status: "pending",
    chunk_count: 12,
    ingested_at: "2026-12-02T10:00:00",
    validated_at: null,
    validated_by_name: null,
    validated_by_role: null,
    needs_referent_review: false,
    content_changed: false,
    index_sync: "ok",
    ...fields,
  };
}

const LIST = {
  counts: { pending: 1, changes_requested: 0, validated: 1, rejected: 0 },
  items: [
    summary({ id: "d1", title: "Guide en attente" }),
    summary({
      id: "d2",
      title: "Fiche validée",
      kind: "web",
      language: "en",
      status: "validated",
      validated_at: "2026-12-02T10:00:00",
      validated_by_role: "project_lead",
      needs_referent_review: true,
      content_changed: true,
      index_sync: "failed",
    }),
  ],
};

function renderView(client = makeQueryClient()) {
  render(
    <QueryClientProvider client={client}>
      <DocumentsView />
    </QueryClientProvider>,
  );
}

test("les documents s'affichent dans l'ordre de l'API avec statut et alertes", async () => {
  fakeApi(() => ({ status: 200, data: LIST }));

  renderView();

  const rows = await screen.findAllByRole("row");
  expect(rows).toHaveLength(3); // en-tête + 2 documents
  const first = within(rows[1]);
  expect(first.getByRole("link", { name: "Guide en attente" }).getAttribute("href")).toBe(
    "/documents/d1",
  );
  expect(first.getByText("En attente")).toBeTruthy();
  expect(first.getByText("Aucune")).toBeTruthy();
  const second = within(rows[2]);
  expect(second.getByText("Validé")).toBeTruthy();
  expect(second.getByText("Fiche Web · Anglais")).toBeTruthy();
  expect(second.getByText("Responsable du projet")).toBeTruthy();
  expect(second.getByText("À relire par le référent")).toBeTruthy();
  expect(second.getByText("Contenu modifié depuis la décision")).toBeTruthy();
  expect(second.getByText("Recopie Qdrant en échec")).toBeTruthy();
});

test("les compteurs par statut s'affichent sur les filtres", async () => {
  fakeApi(() => ({ status: 200, data: LIST }));

  renderView();

  const statusGroup = within(await screen.findByRole("group", { name: "Statut" }));
  expect((await statusGroup.findByRole("button", { name: /Tous/ })).textContent).toContain("2");
  expect(statusGroup.getByRole("button", { name: /En attente/ }).textContent).toContain("1");
});

test("les filtres de l'URL partent dans la requête", async () => {
  search = new URLSearchParams("status=validated&q=HEARTS");
  const requests = fakeApi(() => ({ status: 200, data: { ...LIST, items: [] } }));

  renderView();

  expect(await screen.findByText("Aucun document ne correspond à ces filtres.")).toBeTruthy();
  expect(requests[0].params).toEqual({ status: "validated", q: "HEARTS" });
  expect(screen.getByRole("button", { name: /Validé/ }).getAttribute("aria-pressed")).toBe("true");
  expect((screen.getByLabelText("Rechercher dans les titres") as HTMLInputElement).value).toBe(
    "HEARTS",
  );
});

test("changer de filtre met à jour l'URL", async () => {
  search = new URLSearchParams("language=fr");
  fakeApi(() => ({ status: 200, data: LIST }));
  renderView();

  await userEvent.click(await screen.findByRole("button", { name: /Correction demandée/ }));
  expect(replace).toHaveBeenLastCalledWith("/documents?status=changes_requested&language=fr", {
    scroll: false,
  });

  await userEvent.selectOptions(screen.getByLabelText("Type"), "web");
  expect(replace).toHaveBeenLastCalledWith("/documents?language=fr&kind=web", { scroll: false });

  await userEvent.type(screen.getByLabelText("Rechercher dans les titres"), "  diabète  ");
  await userEvent.click(screen.getByRole("button", { name: "Rechercher" }));
  expect(replace).toHaveBeenLastCalledWith("/documents?language=fr&q=diab%C3%A8te", {
    scroll: false,
  });
});

test("une erreur de l'API s'affiche", async () => {
  fakeApi(() => ({ status: 503, data: { detail: "Service indisponible." } }));

  const client = makeQueryClient();
  client.setDefaultOptions({ queries: { retry: false } });
  renderView(client);

  expect((await screen.findByRole("alert")).textContent).toContain(
    "Service indisponible.",
  );
});
