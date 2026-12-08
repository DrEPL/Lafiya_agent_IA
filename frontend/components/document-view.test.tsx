import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { InternalAxiosRequestConfig } from "axios";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { DocumentView } from "@/components/document-view";
import { makeQueryClient } from "@/components/query-provider";
import type { DocumentDetail, ReviewEntry } from "@/lib/schemas";
import { type FakeReply, fakeApi } from "@/lib/test-utils";

vi.mock("next/navigation", () => ({ useParams: () => ({ id: "d1" }) }));

afterEach(cleanup);

function entry(fields: Partial<ReviewEntry>): ReviewEntry {
  return {
    id: "e1",
    action: "validated",
    from_status: "pending",
    to_status: "validated",
    document_hash: "h1",
    reviewer_name: null,
    reviewer_role: null,
    comment: null,
    chunk_refs: [],
    created_at: "2026-12-02T10:00:00",
    ...fields,
  };
}

let detail: DocumentDetail;

beforeEach(() => {
  detail = {
    id: "d1",
    title: "Guide HEARTS",
    source_url: "https://iris.who.int/handle/10665/260422",
    kind: "pdf",
    language: "fr",
    status: "validated",
    chunk_count: 25,
    ingested_at: "2026-12-02T10:00:00",
    validated_at: "2026-12-03T09:00:00",
    validated_by_name: null,
    validated_by_role: "project_lead",
    needs_referent_review: true,
    content_changed: false,
    index_sync: "ok",
    publication_date: null,
    license: null,
    document_hash: "abcdef0123456789abcdef",
    reviewed_hash: "abcdef0123456789abcdef",
    last_comment: null,
    history: [
      entry({
        id: "e1",
        comment: "Statut posé avant l'interface.",
        reviewer_role: "project_lead",
        from_status: null,
      }),
      entry({
        id: "e2",
        action: "commented",
        reviewer_name: "Dr A",
        reviewer_role: "medical_referent",
        comment: "Voir l'extrait 3.",
        chunk_refs: [2],
        created_at: "2026-12-04T09:00:00",
      }),
      entry({
        id: "e3",
        action: "reset_by_ingestion",
        from_status: "validated",
        to_status: "pending",
        created_at: "2026-12-05T09:00:00",
      }),
    ],
  };
});

/** API simulée : fiche, puis 25 extraits servis par pages. */
function route(config: InternalAxiosRequestConfig): FakeReply {
  if (config.url === "/documents/d1") return { status: 200, data: detail };
  if (config.url === "/documents/d1/chunks") {
    const { offset, limit } = config.params as { offset: number; limit: number };
    const items = Array.from({ length: 25 }, (_, i) => ({
      chunk_index: i,
      text: `Texte de l'extrait ${i + 1} <b>brut</b>`,
      token_count: 10,
    })).slice(offset, offset + limit);
    return { status: 200, data: { total: 25, offset, limit, items } };
  }
  return { status: 404, data: { detail: "Introuvable." } };
}

function renderView() {
  const client = makeQueryClient();
  client.setDefaultOptions({ queries: { retry: false } });
  render(
    <QueryClientProvider client={client}>
      <DocumentView />
    </QueryClientProvider>,
  );
}

test("la fiche montre le document, son statut, ses alertes et sa source", async () => {
  fakeApi(route);

  renderView();

  expect(await screen.findByRole("heading", { name: "Guide HEARTS", level: 1 })).toBeTruthy();
  expect(screen.getAllByText("Validé").length).toBeGreaterThan(0);
  expect(screen.getByText("À relire par le référent")).toBeTruthy();
  const source = screen.getByRole("link", { name: detail.source_url });
  expect(source.getAttribute("target")).toBe("_blank");
  expect(source.getAttribute("rel")).toBe("noopener noreferrer");
  expect(screen.getByText("abcdef0123456789")).toBeTruthy();
  expect(screen.getByRole("link", { name: "← Retour à la liste" }).getAttribute("href")).toBe(
    "/documents",
  );
});

test("une source locale reste du texte, sans lien", async () => {
  detail.source_url = "data/pdf/OMS_Guide.pdf";
  fakeApi(route);

  renderView();

  expect(await screen.findByText("data/pdf/OMS_Guide.pdf")).toBeTruthy();
  expect(screen.queryByRole("link", { name: "data/pdf/OMS_Guide.pdf" })).toBeNull();
});

test("l'historique va du plus récent au plus ancien, avec auteurs et extraits cités", async () => {
  fakeApi(route);

  renderView();

  const history = (await screen.findByRole("heading", { name: "Historique" })).parentElement!;
  const items = within(history).getAllByRole("listitem");
  expect(items[0].textContent).toContain("Remis en attente par l'ingestion");
  expect(items[0].textContent).toContain("Ingestion");
  expect(items[1].textContent).toContain("Dr A (Référent médical)");
  expect(items[1].textContent).toContain("Extraits cités : 3");
  expect(items[2].textContent).toContain("Responsable du projet");
  expect(items[2].textContent).toContain("Statut posé avant l'interface.");
});

test("les extraits se lisent par pages, comme du texte", async () => {
  const requests = fakeApi(route);
  renderView();

  expect(await screen.findAllByText("Extraits 1 à 20 sur 25")).toHaveLength(2);
  expect(screen.getAllByText("Texte de l'extrait 1 <b>brut</b>")).toHaveLength(1);

  await userEvent.click(screen.getAllByRole("button", { name: "Suivants" })[0]);

  expect(await screen.findAllByText("Extraits 21 à 25 sur 25")).toHaveLength(2);
  expect(screen.getByText("Extrait 25")).toBeTruthy();
  expect(
    requests.filter((r) => r.url === "/documents/d1/chunks").map((r) => r.params),
  ).toEqual([
    { offset: 0, limit: 20 },
    { offset: 20, limit: 20 },
  ]);
});

test("un extrait se coche pour être cité", async () => {
  fakeApi(route);
  renderView();

  const box = (await screen.findAllByRole("checkbox", { name: "Citer" }))[2] as HTMLInputElement;
  await userEvent.click(box);

  expect(box.checked).toBe(true);
  await userEvent.click(box);
  expect(box.checked).toBe(false);
});

test("un document inconnu affiche le message de l'API", async () => {
  fakeApi(() => ({ status: 404, data: { detail: "Document introuvable." } }));

  renderView();

  expect((await screen.findByRole("alert")).textContent).toContain("Document introuvable.");
});

test("Qdrant indisponible : la fiche reste lisible, les extraits signalent l'erreur", async () => {
  fakeApi((config) =>
    config.url === "/documents/d1/chunks"
      ? { status: 503, data: { detail: "Qdrant ne répond pas." } }
      : route(config),
  );

  renderView();

  expect(await screen.findByRole("heading", { name: "Guide HEARTS", level: 1 })).toBeTruthy();
  expect((await screen.findByRole("alert")).textContent).toContain("Qdrant ne répond pas.");
});
