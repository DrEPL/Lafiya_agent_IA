import { expect, test } from "vitest";

import { filtersToQuery, parseFilters } from "@/lib/filters";
import { formatDate } from "@/lib/labels";

test("les filtres valides sont lus dans l'URL", () => {
  const filters = parseFilters(
    new URLSearchParams("status=changes_requested&language=fr&kind=pdf&q=%20HEARTS%20"),
  );

  expect(filters).toEqual({ status: "changes_requested", language: "fr", kind: "pdf", q: "HEARTS" });
});

test("une valeur inconnue est ignorée", () => {
  const filters = parseFilters(new URLSearchParams("status=approved&language=FR!&kind=video&q="));

  expect(filters).toEqual({});
});

test("les filtres s'écrivent dans l'URL sans valeur vide", () => {
  expect(filtersToQuery({ status: "pending", q: "diabète" })).toBe("?status=pending&q=diab%C3%A8te");
  expect(filtersToQuery({})).toBe("");
});

test("une date sans fuseau est lue comme UTC", () => {
  expect(formatDate("2026-12-02T10:00:00", "UTC")).toBe(formatDate("2026-12-02T10:00:00Z", "UTC"));
  expect(formatDate("2026-12-02T10:00:00+00:00", "UTC")).toContain("10:00");
  expect(formatDate(null)).toBe("");
});
