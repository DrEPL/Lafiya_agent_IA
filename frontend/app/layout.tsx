import type { Metadata } from "next";
import { Suspense } from "react";

import { QueryProvider } from "@/components/query-provider";
import { SessionBar } from "@/components/session-bar";

import "./globals.css";

export const metadata: Metadata = {
  title: "Lafiya, validation du corpus",
  description: "Relecture et validation des documents du corpus de Lafiya",
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="fr" className="h-full antialiased">
      <body className="flex min-h-full flex-col">
        <QueryProvider>
          {/* Le bandeau lit le chemin (usePathname) : sous Suspense pour les routes dynamiques */}
          <Suspense fallback={null}>
            <SessionBar />
          </Suspense>
          {children}
        </QueryProvider>
      </body>
    </html>
  );
}
