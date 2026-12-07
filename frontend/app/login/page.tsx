import type { Metadata } from "next";
import { Suspense } from "react";

import { LoginForm } from "@/components/login-form";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export const metadata: Metadata = { title: "Connexion, validation du corpus Lafiya" };

export default function LoginPage() {
  return (
    <main className="flex flex-1 items-center justify-center px-6 py-16">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle>Validation du corpus</CardTitle>
          <CardDescription>
            Connectez-vous avec la clé d&apos;accès personnelle remise par le responsable du
            projet.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {/* useSearchParams (paramètre next) : rendu côté navigateur sous Suspense */}
          <Suspense fallback={null}>
            <LoginForm />
          </Suspense>
        </CardContent>
      </Card>
    </main>
  );
}
