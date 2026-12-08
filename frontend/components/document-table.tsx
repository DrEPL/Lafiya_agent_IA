import Link from "next/link";

import { StatusBadge } from "@/components/status-badge";
import { Badge } from "@/components/ui/badge";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatDate, KIND_LABELS, languageLabel, ROLE_LABELS } from "@/lib/labels";
import type { DocumentSummary } from "@/lib/schemas";

/** Alertes d'un document : ce qui demande l'attention du référent. */
export function DocumentAlerts({ document }: { document: DocumentSummary }) {
  return (
    <div className="flex flex-wrap gap-1">
      {document.needs_referent_review ? (
        <Badge variant="outline">À relire par le référent</Badge>
      ) : null}
      {document.content_changed ? (
        <Badge variant="outline">Contenu modifié depuis la décision</Badge>
      ) : null}
      {document.index_sync === "failed" ? (
        <Badge variant="destructive">Recopie Qdrant en échec</Badge>
      ) : null}
      {document.index_sync === "pending" ? (
        <Badge variant="secondary">Recopie Qdrant en cours</Badge>
      ) : null}
    </div>
  );
}

function LastDecision({ document }: { document: DocumentSummary }) {
  if (!document.validated_at) return <span className="text-muted-foreground">Aucune</span>;
  const who =
    document.validated_by_name ??
    (document.validated_by_role ? ROLE_LABELS[document.validated_by_role] : null);
  return (
    <div className="flex flex-col">
      {who ? <span>{who}</span> : null}
      <span className="text-muted-foreground text-xs">{formatDate(document.validated_at)}</span>
    </div>
  );
}

export function DocumentTable({ documents }: { documents: DocumentSummary[] }) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Document</TableHead>
          <TableHead>Statut</TableHead>
          <TableHead className="text-right">Extraits</TableHead>
          <TableHead>Dernière décision</TableHead>
          <TableHead>Alertes</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {documents.map((document) => (
          <TableRow key={document.id}>
            <TableCell className="max-w-md min-w-48 whitespace-normal">
              <Link
                href={`/documents/${encodeURIComponent(document.id)}`}
                className="font-medium hover:underline"
              >
                {document.title}
              </Link>
              <div className="text-muted-foreground text-xs">
                {KIND_LABELS[document.kind]} · {languageLabel(document.language)}
              </div>
            </TableCell>
            <TableCell>
              <StatusBadge status={document.status} />
            </TableCell>
            <TableCell className="text-right tabular-nums">{document.chunk_count}</TableCell>
            <TableCell>
              <LastDecision document={document} />
            </TableCell>
            <TableCell className="whitespace-normal">
              <DocumentAlerts document={document} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
