import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Lafiya, validation du corpus",
  description: "Relecture et validation des documents du corpus de Lafiya",
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="fr" className="h-full antialiased">
      <body className="flex min-h-full flex-col">{children}</body>
    </html>
  );
}
