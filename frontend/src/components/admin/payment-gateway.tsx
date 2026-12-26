"use client";

import * as React from "react";
import useSWR from "swr";

import { useAuth } from "@/components/auth-provider";
import { Button, Card, LoadError, Select } from "@/components/ui/primitives";
import { useToast } from "@/components/ui/toast";
import { ApiError, api } from "@/lib/api";
import type { PaymentGateways } from "@/lib/types";

const KEY = "/admin/payment-gateway/";

/** Which gateway new top-ups go through. Payments already open stay on theirs. */
export function PaymentGateway() {
  const { can } = useAuth();
  const toast = useToast();
  const { data, error, mutate } = useSWR<PaymentGateways>(KEY);
  const [picked, setPicked] = React.useState("");
  const [busy, setBusy] = React.useState(false);

  if (error && !data) {
    return (
      <Card>
        <LoadError what="the payment gateway" onRetry={() => mutate()} />
      </Card>
    );
  }
  if (!data) return null;

  const value = picked || data.active;
  const name = (key: string) => data.gateways.find((item) => item.key === key)?.name ?? key;

  async function save() {
    setBusy(true);
    try {
      const next = await api.post<PaymentGateways>(KEY, { gateway: value });
      await mutate(next, { revalidate: false });
      setPicked("");
      toast.success(`New top-ups now use ${name(value)}`);
    } catch (caught) {
      toast.error("Could not switch gateway", caught instanceof ApiError ? caught.message : "Try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card className="flex flex-wrap items-center justify-between gap-3 p-4">
      <div className="min-w-0">
        <p className="text-sm font-semibold text-ink">New top-ups use {name(data.active)}</p>
        <p className="text-caption text-ink-muted">
          Payments already started finish on the gateway they began with.
        </p>
      </div>
      {can("PROVIDER_MANAGE") ? (
        <div className="flex items-center gap-2">
          <Select
            aria-label="Payment gateway"
            value={value}
            disabled={busy}
            onChange={(event) => setPicked(event.target.value)}
          >
            {data.gateways.map((item) => (
              <option key={item.key} value={item.key} disabled={!item.ready}>
                {item.ready ? item.name : `${item.name} (no live keys)`}
              </option>
            ))}
          </Select>
          <Button onClick={save} loading={busy} disabled={value === data.active}>
            Switch
          </Button>
        </div>
      ) : null}
    </Card>
  );
}
