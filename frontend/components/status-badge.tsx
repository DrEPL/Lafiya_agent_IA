import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import { STATUS_LABELS } from "@/lib/labels";
import type { ValidationStatus } from "@/lib/schemas";

// Une couleur par statut, la même dans la liste, la fiche et l'historique
export const STATUS_STYLES: Record<ValidationStatus, string> = {
  pending: "bg-amber-100 text-amber-900 dark:bg-amber-900/40 dark:text-amber-100",
  changes_requested: "bg-orange-100 text-orange-900 dark:bg-orange-900/40 dark:text-orange-100",
  validated: "bg-emerald-100 text-emerald-900 dark:bg-emerald-900/40 dark:text-emerald-100",
  rejected: "bg-red-100 text-red-900 dark:bg-red-900/40 dark:text-red-100",
};

export function StatusBadge({
  status,
  className,
}: {
  status: ValidationStatus;
  className?: string;
}) {
  return (
    <Badge className={cn(STATUS_STYLES[status], className)} data-status={status}>
      {STATUS_LABELS[status]}
    </Badge>
  );
}
