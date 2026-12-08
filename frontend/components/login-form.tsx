"use client";

import { useMutation } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { apiErrorMessage, login, safeNextPath } from "@/lib/api";
import { LoginForm as LoginFormSchema } from "@/lib/schemas";

export function LoginForm() {
  const router = useRouter();
  const next = safeNextPath(useSearchParams().get("next"));
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const mutation = useMutation({
    mutationFn: (credentials: { username: string; password: string }) =>
      login(credentials.username, credentials.password),
    onSuccess: () => {
      setPassword("");
      router.replace(next);
    },
    onError: () => setPassword(""),
  });

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const result = LoginFormSchema.safeParse({ username, password });
    if (!result.success) {
      setFormError(result.error.issues[0]?.message ?? "Identifiants invalides.");
      return;
    }
    setFormError(null);
    mutation.mutate(result.data);
  }

  const error = formError ?? (mutation.isError ? apiErrorMessage(mutation.error) : null);
  const describedBy = error ? "login-error" : undefined;

  return (
    <form onSubmit={submit} className="flex flex-col gap-4" noValidate>
      <div className="flex flex-col gap-2">
        <Label htmlFor="login-username">Identifiant</Label>
        <Input
          id="login-username"
          name="username"
          autoComplete="username"
          autoCapitalize="none"
          spellCheck={false}
          value={username}
          onChange={(event) => setUsername(event.target.value)}
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy}
          disabled={mutation.isPending}
          autoFocus
        />
      </div>
      <div className="flex flex-col gap-2">
        <Label htmlFor="login-password">Mot de passe</Label>
        <Input
          id="login-password"
          name="password"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy}
          disabled={mutation.isPending}
        />
      </div>
      {error ? (
        <Alert variant="destructive" id="login-error" role="alert">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      <Button type="submit" disabled={mutation.isPending}>
        {mutation.isPending ? "Connexion..." : "Se connecter"}
      </Button>
    </form>
  );
}
