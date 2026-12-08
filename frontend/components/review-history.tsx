import { chunkNumber } from "@/components/chunk-list";
import { StatusBadge } from "@/components/status-badge";
import { ACTION_LABELS, formatDate, ROLE_LABELS } from "@/lib/labels";
import type { ReviewEntry } from "@/lib/schemas";

function author(entry: ReviewEntry): string {
  if (entry.action === "reset_by_ingestion") return "Ingestion";
  if (entry.reviewer_name && entry.reviewer_role) {
    return `${entry.reviewer_name} (${ROLE_LABELS[entry.reviewer_role]})`;
  }
  if (entry.reviewer_role) return ROLE_LABELS[entry.reviewer_role];
  return entry.reviewer_name ?? "Inconnu";
}

/** Historique des décisions et commentaires, du plus récent au plus ancien. */
export function ReviewHistory({ entries }: { entries: ReviewEntry[] }) {
  if (entries.length === 0) {
    return <p className="text-muted-foreground text-sm">Aucune décision pour ce document.</p>;
  }
  return (
    <ol className="flex flex-col gap-3">
      {[...entries].reverse().map((entry) => (
        <li key={entry.id} className="rounded-lg border p-3 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{ACTION_LABELS[entry.action]}</span>
            {entry.action !== "commented" ? (
              <span className="flex items-center gap-1">
                {entry.from_status ? <StatusBadge status={entry.from_status} /> : null}
                {entry.from_status ? <span aria-hidden="true">→</span> : null}
                <StatusBadge status={entry.to_status} />
              </span>
            ) : null}
          </div>
          <div className="text-muted-foreground text-xs">
            {author(entry)} · {formatDate(entry.created_at)}
          </div>
          {entry.comment ? <p className="mt-2 whitespace-pre-wrap">{entry.comment}</p> : null}
          {entry.chunk_refs.length > 0 ? (
            <p className="mt-1 text-muted-foreground text-xs">
              Extraits cités : {entry.chunk_refs.map(chunkNumber).join(", ")}
            </p>
          ) : null}
        </li>
      ))}
    </ol>
  );
}
