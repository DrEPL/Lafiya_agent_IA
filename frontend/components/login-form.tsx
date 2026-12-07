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
  const [key, setKey] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const mutation = useMutation({
    mutationFn: login,
    onSuccess: () => {
      setKey("");
      router.replace(next);
    },
  });

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const result = LoginFormSchema.safeParse({ key });
    if (!result.success) {
      setFormError(result.error.issues[0]?.message ?? "Clé d'accès invalide.");
      return;
    }
    setFormError(null);
    mutation.mutate(result.data.key);
  }

  const error = formError ?? (mutation.isError ? apiErrorMessage(mutation.error) : null);

  return (
    <form onSubmit={submit} className="flex flex-col gap-4" noValidate>
      <div className="flex flex-col gap-2">
        <Label htmlFor="access-key">Clé d&apos;accès</Label>
        <Input
          id="access-key"
          name="key"
          type="password"
          autoComplete="off"
          spellCheck={false}
          value={key}
          onChange={(event) => setKey(event.target.value)}
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? "login-error" : undefined}
          disabled={mutation.isPending}
          autoFocus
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
