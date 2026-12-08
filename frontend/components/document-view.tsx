"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useState, type ReactNode } from "react";

import { ChunkList } from "@/components/chunk-list";
import { DecisionPanel } from "@/components/decision-panel";
import { DocumentAlerts } from "@/components/document-table";
import { ReviewHistory } from "@/components/review-history";
import { StatusBadge } from "@/components/status-badge";
import { SyncAlert } from "@/components/sync-alert";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { apiErrorMessage } from "@/lib/api";
import {
  formatDate,
  INDEX_SYNC_LABELS,
  KIND_LABELS,
  languageLabel,
  ROLE_LABELS,
} from "@/lib/labels";
import { useDocument } from "@/lib/queries";
import type { DocumentDetail } from "@/lib/schemas";

/** Lien seulement pour une adresse web : une source locale reste du texte. */
function SourceLink({ url }: { url: string }) {
  if (!/^https?:\/\//i.test(url)) return <span className="break-all">{url}</span>;
  return (
    <a href={url} target="_blank" rel="noopener noreferrer" className="break-all underline">
      {url}
    </a>
  );
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-muted-foreground text-xs">{label}</dt>
      <dd className="text-sm">{children}</dd>
    </div>
  );
}

function Metadata({ document }: { document: DocumentDetail }) {
  const decidedBy = document.validated_by_name
    ? `${document.validated_by_name}${document.validated_by_role ? ` (${ROLE_LABELS[document.validated_by_role]})` : ""}`
    : document.validated_by_role
      ? ROLE_LABELS[document.validated_by_role]
      : null;
  return (
    <dl className="grid gap-3 sm:grid-cols-2">
      <div className="sm:col-span-2">
        <Field label="Source">
          <SourceLink url={document.source_url} />
        </Field>
      </div>
      <Field label="Type et langue">
        {KIND_LABELS[document.kind]} · {languageLabel(document.language)}
      </Field>
      <Field label="Extraits indexés">{document.chunk_count}</Field>
      <Field label="Date de publication">
        {document.publication_date ? formatDate(document.publication_date) : "Non renseignée"}
      </Field>
      <Field label="Licence">{document.license ?? "Non renseignée"}</Field>
      <Field label="Dernière ingestion">{formatDate(document.ingested_at)}</Field>
      <Field label="Dernière décision">
        {document.validated_at
          ? `${decidedBy ?? "Inconnu"}, ${formatDate(document.validated_at)}`
          : "Aucune"}
      </Field>
      <Field label="Qdrant">{INDEX_SYNC_LABELS[document.index_sync]}</Field>
      <Field label="Empreinte du contenu">
        <code className="text-xs" title={document.document_hash}>
          {document.document_hash.slice(0, 16)}
        </code>
      </Field>
      {document.last_comment ? (
        <div className="sm:col-span-2">
          <Field label="Dernier commentaire de décision">
            <span className="whitespace-pre-wrap">{document.last_comment}</span>
          </Field>
        </div>
      ) : null}
    </dl>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-3">
      <h2 className="font-heading font-semibold text-lg">{title}</h2>
      {children}
    </section>
  );
}

/** Fiche d'un document : informations, décision, historique et extraits. */
export function DocumentView() {
  const { id } = useParams<{ id: string }>();
  const document = useDocument(id);
  const [selected, setSelected] = useState<number[]>([]);

  function toggle(chunkIndex: number) {
    setSelected((current) =>
      current.includes(chunkIndex)
        ? current.filter((index) => index !== chunkIndex)
        : [...current, chunkIndex].sort((a, b) => a - b),
    );
  }

  const back = (
    <Link href="/documents" className="text-muted-foreground text-sm hover:underline">
      ← Retour à la liste
    </Link>
  );

  if (document.isPending) {
    return (
      <>
        {back}
        <p className="text-muted-foreground text-sm" role="status">
          Chargement du document...
        </p>
      </>
    );
  }
  if (document.isError) {
    return (
      <>
        {back}
        <Alert variant="destructive" role="alert">
          <AlertDescription>{apiErrorMessage(document.error)}</AlertDescription>
        </Alert>
      </>
    );
  }

  const data = document.data;
  return (
    <>
      {back}
      <header className="flex flex-col gap-2">
        <h1 className="font-heading font-semibold text-2xl">{data.title}</h1>
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={data.status} />
          <DocumentAlerts document={data} />
        </div>
      </header>
      <SyncAlert document={data} />
      <Metadata document={data} />
      <Section title="Décision">
        <DecisionPanel document={data} selected={selected} onDone={() => setSelected([])} />
      </Section>
      <Section title="Historique">
        <ReviewHistory entries={data.history} />
      </Section>
      <Section title="Extraits">
        <ChunkList documentId={data.id} selected={selected} onToggle={toggle} />
      </Section>
    </>
  );
}
