import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";

import Home from "@/app/page";

afterEach(cleanup);

test("la page d'accueil présente l'interface de validation", () => {
  render(<Home />);

  expect(screen.getByRole("heading", { name: "Lafiya, validation du corpus" })).toBeTruthy();
});
