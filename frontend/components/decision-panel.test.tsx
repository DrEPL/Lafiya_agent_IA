import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { InternalAxiosRequestConfig } from "axios";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { DecisionPanel } from "@/components/decision-panel";
import { DocumentView } from "@/components/document-view";
import { makeQueryClient } from "@/components/query-provider";
import type { DocumentDetail, DocumentSummary, Reviewer } from "@/lib/schemas";
import {
  type FakeReply,
  fakeApi,
  type RecordedRequest,
  reviewer as baseReviewer,
} from "@/lib/test-utils";

vi.mock("next/navigation", () => ({ useParams: () => ({ id: "d1" }) }));

afterEach(cleanup);

let detail: DocumentDetail;
let account: Reviewer;
let decisionReply: FakeReply | null;

beforeEach(() => {
  account = { ...baseReviewer, role: "medical_referent", can_decide: true } as Reviewer;
  decisionReply = null;
  detail = {
    id: "d1",
    title: "Guide HEARTS",
    source_url: "https://iris.who.int/handle/10665/1",
    kind: "pdf",
    language: "fr",
    status: "pending",
    chunk_count: 2,
    ingested_at: "2026-12-02T10:00:00",
    validated_at: null,
    validated_by_name: null,
    validated_by_role: null,
    needs_referent_review: false,
    content_changed: false,
    index_sync: "ok",
    publication_date: null,
    license: null,
    document_hash: "h1",
    reviewed_hash: null,
    last_comment: null,
    history: [],
  };
});

const NEXT: DocumentSummary = {
  id: "d2",
  title: "Fiche suivante",
  source_url: "https://www.who.int/fr/x",
  kind: "web",
  language: "fr",
  status: "pending",
  chunk_count: 3,
  ingested_at: "2026-12-02T10:00:00",
  validated_at: null,
  validated_by_name: null,
  validated_by_role: null,
  needs_referent_review: false,
  content_changed: false,
  index_sync: "ok",
};

/** API simulée : le document change selon les décisions reçues. */
function route(config: InternalAxiosRequestConfig): FakeReply {
  const url = config.url ?? "";
  const body = typeof config.data === "string" ? JSON.parse(config.data) : config.data;
  if (url === "/auth/me") return { status: 200, data: account };
  if (url === "/documents") return { status: 200, data: { counts: {}, items: [detail, NEXT] } };
  if (url === "/documents/d1") return { status: 200, data: detail };
  if (url === "/documents/d1/chunks") {
    return {
      status: 200,
      data: {
        total: 2,
        offset: 0,
        limit: 20,
        items: [
          { chunk_index: 0, text: "Premier extrait", token_count: 5 },
          { chunk_index: 1, text: "Second extrait", token_count: 5 },
        ],
      },
    };
  }
  if (url === "/documents/d1/decision") {
    if (decisionReply) return decisionReply;
    detail = {
      ...detail,
      status: body.action,
      index_sync: "ok",
      last_comment: body.comment ?? null,
      history: [
        ...detail.history,
        {
          id: `e${detail.history.length + 1}`,
          action: body.action,
          from_status: detail.status,
          to_status: body.action,
          document_hash: body.document_hash,
          reviewer_name: account.display_name,
          reviewer_role: account.role,
          comment: body.comment ?? null,
          chunk_refs: body.chunk_refs ?? [],
          created_at: "2026-12-08T09:00:00",
        },
      ],
    };
    return { status: 200, data: detail };
  }
  if (url === "/documents/d1/comments") {
    detail = {
      ...detail,
      history: [
        ...detail.history,
        {
          id: "c1",
          action: "commented",
          from_status: detail.status,
          to_status: detail.status,
          document_hash: detail.document_hash,
          reviewer_name: account.display_name,
          reviewer_role: account.role,
          comment: body.comment,
          chunk_refs: body.chunk_refs,
          created_at: "2026-12-08T09:00:00",
        },
      ],
    };
    return { status: 201, data: detail };
  }
  if (url === "/documents/d1/resync") {
    detail = { ...detail, index_sync: "ok" };
    return { status: 200, data: detail };
  }
  return { status: 404, data: { detail: "Introuvable." } };
}

function client() {
  const queryClient = makeQueryClient();
  queryClient.setDefaultOptions({ queries: { retry: false } });
  return queryClient;
}

function renderPanel(selected: number[] = []) {
  const onDone = vi.fn();
  render(
    <QueryClientProvider client={client()}>
      <DecisionPanel document={detail} selected={selected} onDone={onDone} />
    </QueryClientProvider>,
  );
  return { onDone };
}

const decisions = (requests: RecordedRequest[]) =>
  requests.filter((r) => r.url === "/documents/d1/decision");

test("un rejet sans commentaire est refusé avant tout appel", async () => {
  const requests = fakeApi(route);
  renderPanel();

  await userEvent.click(await screen.findByRole("button", { name: "Rejeter" }));

  expect(screen.getByRole("alert").textContent).toContain("Un commentaire est obligatoire");
  expect(screen.queryByRole("alertdialog")).toBeNull();
  expect(decisions(requests)).toHaveLength(0);
});

test("annuler la confirmation n'envoie rien", async () => {
  const requests = fakeApi(route);
  renderPanel();

  await userEvent.click(await screen.findByRole("button", { name: "Valider" }));
  const dialog = await screen.findByRole("alertdialog");
  expect(within(dialog).getByText("Valider ce document ?")).toBeTruthy();
  await userEvent.click(within(dialog).getByRole("button", { name: "Annuler" }));

  await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
  expect(decisions(requests)).toHaveLength(0);
});

test("une décision confirmée part avec le hash lu et les extraits cités", async () => {
  const requests = fakeApi(route);
  const { onDone } = renderPanel([0, 1]);

  expect(await screen.findByText("Extraits cités : 1, 2")).toBeTruthy();
  await userEvent.type(screen.getByLabelText("Commentaire"), "  Chiffres faux  ");
  await userEvent.click(screen.getByRole("button", { name: "Demander une correction" }));
  const dialog = await screen.findByRole("alertdialog");
  expect(dialog.textContent).toContain("retiré des réponses de Lafiya");
  await userEvent.click(within(dialog).getByRole("button", { name: "Confirmer" }));

  expect(await screen.findByText("Décision enregistrée.")).toBeTruthy();
  expect(decisions(requests)[0].data).toEqual({
    action: "changes_requested",
    document_hash: "h1",
    comment: "Chiffres faux",
    chunk_refs: [0, 1],
  });
  expect(onDone).toHaveBeenCalledOnce();
  expect((screen.getByLabelText("Commentaire") as HTMLTextAreaElement).value).toBe("");
  const nextLink = await screen.findByRole("link", { name: /Fiche suivante/ });
  expect(nextLink.getAttribute("href")).toBe("/documents/d2");
});

test("le responsable du projet est prévenu que sa validation sera relue", async () => {
  account = { ...account, role: "project_lead" };
  fakeApi(route);
  renderPanel();

  await userEvent.click(await screen.findByRole("button", { name: "Valider" }));

  expect((await screen.findByRole("alertdialog")).textContent).toContain(
    "restera à relire par le référent médical",
  );
});

test("un document modifié pendant la lecture propose de recharger", async () => {
  decisionReply = {
    status: 409,
    data: { detail: "Le document a changé pendant la lecture : rechargez-le." },
  };
  const requests = fakeApi(route);
  renderPanel();

  await userEvent.click(await screen.findByRole("button", { name: "Valider" }));
  await userEvent.click(
    within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Confirmer" }),
  );

  expect((await screen.findByRole("alert")).textContent).toContain("Le document a changé");
  await userEvent.click(screen.getByRole("button", { name: "Recharger le document" }));
  await waitFor(() => expect(screen.queryByText(/Le document a changé/)).toBeNull());
  expect(decisions(requests)).toHaveLength(1);
});

test("un commentaire seul ne change pas le statut", async () => {
  const requests = fakeApi(route);
  renderPanel([1]);

  await userEvent.type(await screen.findByLabelText("Commentaire"), "Voir la source");
  await userEvent.click(screen.getByRole("button", { name: "Commenter sans décider" }));

  expect(await screen.findByText("Commentaire ajouté.")).toBeTruthy();
  expect(requests.find((r) => r.url === "/documents/d1/comments")?.data).toEqual({
    comment: "Voir la source",
    chunk_refs: [1],
  });
  expect(decisions(requests)).toHaveLength(0);
});

test("un commentaire vide est refusé", async () => {
  const requests = fakeApi(route);
  renderPanel();

  await userEvent.click(await screen.findByRole("button", { name: "Commenter sans décider" }));

  expect(screen.getByRole("alert").textContent).toContain("Le commentaire est vide.");
  expect(requests.some((r) => r.url === "/documents/d1/comments")).toBe(false);
});

test("sans droit de décider, seul le commentaire est proposé", async () => {
  account = { ...account, can_decide: false };
  fakeApi(route);
  renderPanel();

  expect(await screen.findByRole("button", { name: "Commenter sans décider" })).toBeTruthy();
  await waitFor(() => expect(screen.queryByRole("button", { name: "Valider" })).toBeNull());
});

test("dans la fiche, la décision met à jour le statut et l'historique", async () => {
  fakeApi(route);
  render(
    <QueryClientProvider client={client()}>
      <DocumentView />
    </QueryClientProvider>,
  );

  await userEvent.click((await screen.findAllByRole("checkbox", { name: "Citer" }))[1]);
  await userEvent.click(screen.getByRole("button", { name: "Valider" }));
  await userEvent.click(
    within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Confirmer" }),
  );

  const history = (await screen.findByRole("heading", { name: "Historique" })).parentElement!;
  expect(await within(history).findByText("Extraits cités : 2")).toBeTruthy();
  const header = screen.getByRole("heading", { level: 1 }).parentElement!;
  expect(within(header).getByText("Validé")).toBeTruthy();
  // La sélection est vidée après la décision
  expect(screen.getAllByRole("checkbox").every((box) => !(box as HTMLInputElement).checked)).toBe(
    true,
  );
});

test("une recopie Qdrant en échec se relance depuis la fiche", async () => {
  detail = { ...detail, status: "rejected", index_sync: "failed" };
  const requests = fakeApi(route);
  render(
    <QueryClientProvider client={client()}>
      <DocumentView />
    </QueryClientProvider>,
  );

  const alert = await screen.findByText("La recopie du statut dans Qdrant a échoué");
  expect(alert.parentElement?.textContent).toContain("peut encore servir aux réponses");
  await userEvent.click(screen.getByRole("button", { name: "Réessayer" }));

  await waitFor(() =>
    expect(screen.queryByText("La recopie du statut dans Qdrant a échoué")).toBeNull(),
  );
  expect(requests.filter((r) => r.url === "/documents/d1/resync")).toHaveLength(1);
});
