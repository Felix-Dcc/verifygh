"use client";

import * as React from "react";
import useSWR from "swr";

import { useAuth } from "@/components/auth-provider";
import { Dialog } from "@/components/ui/dialog";
import { Alert, Badge, Button, Card, CardHeader, Field, LoadError, Skeleton, Textarea } from "@/components/ui/primitives";
import { useToast } from "@/components/ui/toast";
import { ApiError, api } from "@/lib/api";
import { formatDateTime } from "@/lib/format";

/**
 * Payment callbacks that were verified as coming from the provider but never
 * applied. Retrying is always safe: the provider is asked what happened before
 * anything is credited, and a payment can never be credited twice.
 */

interface FailedEvent {
  id: string;
  provider: string;
  event_type: string;
  reference: string;
  error: string;
  created_at: string;
  payload_preview: string;
  payment: { reference: string; status: string; amount: string; user_email: string; credited: boolean } | null;
}

interface FailedList {
  count: number;
  groups: { provider: string; event_type: string; error: string; count: number }[];
  results: FailedEvent[];
}

export function FailedWebhooks({ onChange }: { onChange?: () => void }) {
  const { can } = useAuth();
  const toast = useToast();
  const canAct = can("WALLET_ADJUST");
  const { data, error, mutate } = useSWR<FailedList>("/admin/webhook-events/");
  const [busy, setBusy] = React.useState<string | null>(null);
  const [dismissing, setDismissing] = React.useState<FailedEvent | null>(null);
  const [note, setNote] = React.useState("");

  async function refresh() {
    await mutate();
    onChange?.();
  }

  async function retry(id?: string) {
    setBusy(id ?? "all");
    try {
      const result = await api.post<{ retried: number; applied: number; still_failing: number }>(
        id ? `/admin/webhook-events/${id}/retry/` : "/admin/webhook-events/retry/",
        {},
      );
      if (result.applied > 0) {
        toast.success(`${result.applied} applied`, `${result.still_failing} still need attention.`);
      } else {
        toast.error("Nothing could be applied", "Check the error on each one below.");
      }
      await refresh();
    } catch (caught) {
      toast.error("Retry failed", caught instanceof ApiError ? caught.message : "Try again.");
    } finally {
      setBusy(null);
    }
  }

  async function dismiss() {
    if (!dismissing) return;
    setBusy(dismissing.id);
    try {
      await api.post(`/admin/webhook-events/${dismissing.id}/dismiss/`, { note });
      toast.success("Dismissed");
      setDismissing(null);
      setNote("");
      await refresh();
    } catch (caught) {
      toast.error("Could not dismiss", caught instanceof ApiError ? caught.message : "Try again.");
    } finally {
      setBusy(null);
    }
  }

  if (error && !data) {
    return (
      <Card>
        <LoadError what="the failed payment callbacks" onRetry={() => mutate()} />
      </Card>
    );
  }
  if (!data) {
    return (
      <Card className="p-5">
        <Skeleton className="h-24 w-full" />
      </Card>
    );
  }
  if (data.count === 0) return null;

  return (
    <Card id="failed-webhooks">
      <CardHeader
        title={`${data.count} payment callbacks failed to process`}
        description="Verified as coming from the provider, but never applied. A customer may have paid without being credited."
        action={
          canAct ? (
            <Button size="sm" onClick={() => retry()} loading={busy === "all"} disabled={Boolean(busy)}>
              Retry all
            </Button>
          ) : undefined
        }
      />
      <div className="space-y-4 px-4 pb-5 sm:px-5">
        {!canAct ? (
          <Alert tone="info" title="View only">
            Retrying or dismissing can change a wallet, so it needs a super admin.
          </Alert>
        ) : null}

        <div className="rounded-lg bg-sunken px-3 py-2">
          <p className="text-caption font-medium text-ink">By cause</p>
          <ul className="mt-1 space-y-1">
            {data.groups.map((group) => (
              <li key={`${group.provider}-${group.event_type}-${group.error}`} className="text-caption text-ink-soft">
                <span className="font-medium text-ink">{group.count}×</span> {group.provider} ·{" "}
                {group.event_type} · {group.error || "no error recorded"}
              </li>
            ))}
          </ul>
        </div>

        <ul className="divide-y divide-line">
          {data.results.map((event) => (
            <li key={event.id} className="py-3">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone="neutral">{event.provider}</Badge>
                    <span className="text-sm font-medium text-ink">{event.event_type}</span>
                    {event.payment ? (
                      <Badge tone={event.payment.credited ? "success" : "danger"}>
                        {event.payment.credited ? "Credited" : `Not credited · ${event.payment.status}`}
                      </Badge>
                    ) : null}
                  </div>
                  {event.payment ? (
                    <p className="mt-1 text-sm text-ink-soft">
                      GH₵ {event.payment.amount} · {event.payment.user_email} · {event.payment.reference}
                    </p>
                  ) : (
                    <p className="mt-1 text-sm text-ink-soft">No payment of ours is named.</p>
                  )}
                  <p className="mt-1 break-all text-caption text-danger-700">{event.error || "No error recorded"}</p>
                  <p className="mt-1 text-caption text-ink-muted">{formatDateTime(event.created_at)}</p>
                </div>
                {canAct ? (
                  <div className="flex gap-2">
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => retry(event.id)}
                      loading={busy === event.id}
                      disabled={Boolean(busy)}
                    >
                      Retry
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => setDismissing(event)} disabled={Boolean(busy)}>
                      Dismiss
                    </Button>
                  </div>
                ) : null}
              </div>
            </li>
          ))}
        </ul>
      </div>

      <Dialog
        open={Boolean(dismissing)}
        onClose={() => setDismissing(null)}
        title="Dismiss this callback?"
        description="Only for callbacks that move no customer money. A callback for a payment that is still open can't be dismissed."
        dismissible={busy === null}
        footer={
          <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
            <Button variant="secondary" onClick={() => setDismissing(null)} disabled={busy !== null}>
              Cancel
            </Button>
            <Button onClick={dismiss} loading={busy === dismissing?.id} disabled={note.trim().length < 5}>
              Dismiss
            </Button>
          </div>
        }
      >
        <Field label="Why does it need no action?" htmlFor="dismiss-note" required hint="Recorded permanently.">
          <Textarea
            id="dismiss-note"
            rows={3}
            value={note}
            onChange={(event) => setNote(event.target.value)}
            placeholder="e.g. Payout notice for our own withdrawal, no customer money"
          />
        </Field>
      </Dialog>
    </Card>
  );
}
