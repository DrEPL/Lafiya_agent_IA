"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AxiosError } from "axios";
import { useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import { safeNextPath, setUnauthorizedHandler } from "@/lib/api";

/** Une erreur 4xx ne se corrige pas en réessayant : seuls le réseau et les 5xx sont rejoués. */
export function shouldRetry(failureCount: number, error: unknown): boolean {
  if (error instanceof AxiosError && error.response && error.response.status < 500) {
    return false;
  }
  return failureCount < 2;
}

export function makeQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: shouldRetry, refetchOnWindowFocus: false, staleTime: 30_000 },
      mutations: { retry: false },
    },
  });
}

export function QueryProvider({ children }: { children: ReactNode }) {
  const [client] = useState(makeQueryClient);
  const router = useRouter();

  useEffect(() => {
    // Session absente ou expirée : rien ne reste en cache, retour à la connexion
    setUnauthorizedHandler(() => {
      client.clear();
      const here = safeNextPath(window.location.pathname + window.location.search);
      router.replace(`/login?next=${encodeURIComponent(here)}`);
    });
    return () => setUnauthorizedHandler(() => {});
  }, [client, router]);

  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}
