"use client";

import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { KIND_LABELS, LANGUAGE_LABELS, STATUS_LABELS, STATUS_ORDER } from "@/lib/labels";
import type { DocumentFilters as Filters, ValidationStatus } from "@/lib/schemas";

const SELECT_CLASS =
  "h-8 rounded-lg border border-input bg-background px-2 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50";

export function DocumentFilters({
  filters,
  counts,
  onChange,
}: {
  filters: Filters;
  counts: Record<string, number> | undefined;
  onChange: (filters: Filters) => void;
}) {
  const [query, setQuery] = useState(filters.q ?? "");
  const total = counts ? Object.values(counts).reduce((sum, n) => sum + n, 0) : undefined;

  function setStatus(status: ValidationStatus | undefined) {
    onChange({ ...filters, status });
  }

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onChange({ ...filters, q: query.trim() || undefined });
  }

  const statusButton = (status: ValidationStatus | undefined, label: string, count?: number) => {
    const active = filters.status === status;
    return (
      <Button
        key={status ?? "all"}
        type="button"
        size="sm"
        variant={active ? "default" : "outline"}
        aria-pressed={active}
        onClick={() => setStatus(status)}
      >
        {label}
        {count !== undefined ? (
          <span className={cn("tabular-nums", active ? "opacity-80" : "text-muted-foreground")}>
            {count}
          </span>
        ) : null}
      </Button>
    );
  };

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap gap-2" role="group" aria-label="Statut">
        {statusButton(undefined, "Tous", total)}
        {STATUS_ORDER.map((status) => statusButton(status, STATUS_LABELS[status], counts?.[status]))}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <label className="sr-only" htmlFor="filter-language">
          Langue
        </label>
        <select
          id="filter-language"
          className={SELECT_CLASS}
          value={filters.language ?? ""}
          onChange={(event) => onChange({ ...filters, language: event.target.value || undefined })}
        >
          <option value="">Toutes les langues</option>
          {["fr", "en"].map((code) => (
            <option key={code} value={code}>
              {LANGUAGE_LABELS[code]}
            </option>
          ))}
        </select>
        <label className="sr-only" htmlFor="filter-kind">
          Type
        </label>
        <select
          id="filter-kind"
          className={SELECT_CLASS}
          value={filters.kind ?? ""}
          onChange={(event) =>
            onChange({ ...filters, kind: (event.target.value || undefined) as Filters["kind"] })
          }
        >
          <option value="">Tous les types</option>
          <option value="pdf">{KIND_LABELS.pdf}</option>
          <option value="web">{KIND_LABELS.web}</option>
        </select>
        <form onSubmit={search} className="flex flex-1 items-center gap-2" role="search">
          <label className="sr-only" htmlFor="filter-query">
            Rechercher dans les titres
          </label>
          <Input
            id="filter-query"
            type="search"
            placeholder="Rechercher dans les titres"
            value={query}
            maxLength={200}
            onChange={(event) => setQuery(event.target.value)}
            className="h-8 min-w-48 flex-1"
          />
          <Button type="submit" size="sm" variant="outline">
            Rechercher
          </Button>
        </form>
      </div>
    </div>
  );
}
