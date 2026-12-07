"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { usePathname, useRouter } from "next/navigation";

import { Button } from "@/components/ui/button";
import { logout, me } from "@/lib/api";
import type { ReviewerRole } from "@/lib/schemas";

export const ROLE_LABELS: Record<ReviewerRole, string> = {
  medical_referent: "Référent médical",
  project_lead: "Responsable du projet",
};

/** Validateur connecté et déconnexion ; masquée sur la page de connexion. */
export function SessionBar() {
  const pathname = usePathname();
  const router = useRouter();
  const queryClient = useQueryClient();
  const onLogin = pathname === "/login";
  const signOut = useMutation({
    mutationFn: logout,
    onSettled: () => {
      queryClient.clear();
      router.replace("/login");
    },
  });
  // Plus de requête « me » dès la déconnexion : elle reviendrait en 401
  const reviewer = useQuery({
    queryKey: ["me"],
    queryFn: me,
    enabled: !onLogin && signOut.isIdle,
  });

  if (onLogin || !reviewer.data) return null;

  return (
    <header className="border-b">
      <div className="mx-auto flex w-full max-w-5xl items-center justify-between gap-4 px-6 py-3">
        <span className="font-heading font-semibold">Lafiya, validation du corpus</span>
        <div className="flex items-center gap-3 text-sm">
          <span>
            {reviewer.data.display_name}
            <span className="text-muted-foreground"> · {ROLE_LABELS[reviewer.data.role]}</span>
          </span>
          <Button
            variant="outline"
            size="sm"
            onClick={() => signOut.mutate()}
            disabled={signOut.isPending}
          >
            Se déconnecter
          </Button>
        </div>
      </div>
    </header>
  );
}
