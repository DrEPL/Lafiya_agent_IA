"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AxiosError } from "axios";
import Link from "next/link";
import { useState } from "react";

import { chunkNumber } from "@/components/chunk-list";
import { Alert, AlertDescription } from "@/components/ui/alert";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { apiErrorMessage, me } from "@/lib/api";
import { queryKeys, useComment, useDecision, useNextToReview } from "@/lib/queries";
import {
  CommentForm,
  type DecisionAction,
  DecisionForm,
  type DocumentDetail,
  MAX_COMMENT_LENGTH,
} from "@/lib/schemas";

const ACTIONS: Record<
  DecisionAction,
  { button: string; title: string; effect: string; variant: "default" | "outline" | "destructive" }
> = {
  validated: {
    button: "Valider",
    title: "Valider ce document ?",
    effect: "Il servira aux réponses de Lafiya dès la confirmation.",
    variant: "default",
  },
  changes_requested: {
    button: "Demander une correction",
    title: "Demander une correction ?",
    effect: "Il sera retiré des réponses de Lafiya jusqu'à une nouvelle décision.",
    variant: "outline",
  },
  rejected: {
    button: "Rejeter",
    title: "Rejeter ce document ?",
    effect: "Il sera retiré des réponses de Lafiya.",
    variant: "destructive",
  },
};

type Outcome = { kind: "decided" | "commented" } | null;

/**
 * Décision sur le document : valider, demander une correction, rejeter, ou
 * commenter sans changer le statut. La décision porte sur le contenu lu
 * (document_hash) : si l'ingestion l'a changé entre-temps, l'API refuse (409).
 */
export function DecisionPanel({
  document,
  selected,
  onDone,
}: {
  document: DocumentDetail;
  selected: number[];
  onDone: () => void;
}) {
  const queryClient = useQueryClient();
  const reviewer = useQuery({ queryKey: ["me"], queryFn: me });
  const decision = useDecision(document.id);
  const commentOnly = useComment(document.id);
  const [comment, setComment] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<DecisionAction | null>(null);
  const [outcome, setOutcome] = useState<Outcome>(null);
  const next = useNextToReview(document.id, outcome !== null);

  const busy = decision.isPending || commentOnly.isPending;
  const canDecide = reviewer.data?.can_decide ?? false;
  const conflict =
    decision.error instanceof AxiosError && decision.error.response?.status === 409;
  const apiError = decision.isError ? decision.error : commentOnly.isError ? commentOnly.error : null;

  function reset(kind: "decided" | "commented") {
    setComment("");
    setFormError(null);
    setOutcome({ kind });
    onDone();
  }

  function ask(action: DecisionAction) {
    const result = DecisionForm.safeParse({ action, comment });
    if (!result.success) {
      setFormError(result.error.issues[0]?.message ?? "Décision invalide.");
      return;
    }
    setFormError(null);
    setOutcome(null);
    setConfirming(action);
  }

  function confirm() {
    if (!confirming) return;
    const text = comment.trim();
    decision.mutate(
      {
        action: confirming,
        document_hash: document.document_hash,
        comment: text || undefined,
        chunk_refs: selected,
      },
      { onSuccess: () => reset("decided") },
    );
    setConfirming(null);
  }

  function sendComment() {
    const result = CommentForm.safeParse({ comment });
    if (!result.success) {
      setFormError(result.error.issues[0]?.message ?? "Commentaire invalide.");
      return;
    }
    setFormError(null);
    setOutcome(null);
    commentOnly.mutate(
      { comment: result.data.comment, chunkRefs: selected },
      { onSuccess: () => reset("commented") },
    );
  }

  function reload() {
    decision.reset();
    void queryClient.invalidateQueries({ queryKey: queryKeys.document(document.id) });
  }

  const pending = confirming ? ACTIONS[confirming] : null;
  const leadNote =
    confirming === "validated" && reviewer.data?.role === "project_lead"
      ? " Votre validation restera à relire par le référent médical."
      : "";

  return (
    <div className="flex flex-col gap-3 rounded-lg border p-4">
      <div className="flex flex-col gap-2">
        <Label htmlFor="review-comment">Commentaire</Label>
        <Textarea
          id="review-comment"
          value={comment}
          maxLength={MAX_COMMENT_LENGTH}
          rows={4}
          placeholder="Obligatoire pour un rejet ou une demande de correction"
          onChange={(event) => setComment(event.target.value)}
          aria-invalid={formError ? true : undefined}
          aria-describedby={formError ? "decision-error" : undefined}
          disabled={busy}
        />
        <p className="text-muted-foreground text-xs">
          {selected.length > 0
            ? `Extraits cités : ${selected.map(chunkNumber).join(", ")}`
            : "Cochez « Citer » sur un extrait pour le joindre à la décision."}
        </p>
      </div>

      {formError ? (
        <Alert variant="destructive" id="decision-error" role="alert">
          <AlertDescription>{formError}</AlertDescription>
        </Alert>
      ) : null}

      {conflict ? (
        <Alert variant="destructive" role="alert">
          <AlertDescription className="flex flex-col gap-2">
            <span>{apiErrorMessage(decision.error)}</span>
            <Button size="sm" variant="outline" className="w-fit" onClick={reload}>
              Recharger le document
            </Button>
          </AlertDescription>
        </Alert>
      ) : apiError ? (
        <Alert variant="destructive" role="alert">
          <AlertDescription>{apiErrorMessage(apiError)}</AlertDescription>
        </Alert>
      ) : null}

      {outcome ? (
        <Alert role="status">
          <AlertDescription className="flex flex-col gap-1">
            <span>
              {outcome.kind === "decided" ? "Décision enregistrée." : "Commentaire ajouté."}
            </span>
            {next.data ? (
              <Link
                href={`/documents/${encodeURIComponent(next.data.id)}`}
                className="underline"
              >
                Document suivant à relire : {next.data.title}
              </Link>
            ) : next.isSuccess ? (
              <span>Aucun autre document à relire.</span>
            ) : null}
          </AlertDescription>
        </Alert>
      ) : null}

      <div className="flex flex-wrap gap-2">
        {canDecide
          ? (Object.keys(ACTIONS) as DecisionAction[]).map((action) => (
              <Button
                key={action}
                variant={ACTIONS[action].variant}
                disabled={busy}
                onClick={() => ask(action)}
              >
                {ACTIONS[action].button}
              </Button>
            ))
          : null}
        <Button variant="ghost" disabled={busy} onClick={sendComment}>
          Commenter sans décider
        </Button>
      </div>

      <AlertDialog open={confirming !== null} onOpenChange={(open) => !open && setConfirming(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{pending?.title}</AlertDialogTitle>
            <AlertDialogDescription>
              « {document.title} ». {pending?.effect}
              {leadNote}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Annuler</AlertDialogCancel>
            <AlertDialogAction
              variant={pending?.variant === "destructive" ? "destructive" : "default"}
              onClick={confirm}
            >
              Confirmer
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
