"use client";

import * as React from "react";
import useSWR from "swr";

import { MetricTile } from "@/components/admin/charts";
import { type Commission, CommissionTable, type Payout, PayoutTable } from "@/components/agents";
import { Dialog } from "@/components/ui/dialog";
import {
  Alert,
  Button,
  Card,
  CardHeader,
  EmptyState,
  Field,
  Input,
  Select,
  Skeleton,
} from "@/components/ui/primitives";
import { useToast } from "@/components/ui/toast";
import { ApiError, api } from "@/lib/api";
import { cedis, detectNetwork, formatDate } from "@/lib/format";
import type { MomoNetwork } from "@/lib/types";

/**
 * The agent's own page: their link, what their customers' purchases earned,
 * and what has been paid out. Only people staff registered as agents see it.
 */

type ActiveAgent = {
  is_agent: true;
  commission_percent: string;
  is_active: boolean;
  payout_details: string;
  payout_phone: string;
  payout_name: string;
  payout_network: string;
  payout_requested_at: string | null;
  networks: MomoNetwork[];
  code: string;
  share_url: string;
  customers: number;
  sales: number;
  sales_volume: string;
  earned: string;
  paid: string;
  balance: string;
  commissions: Commission[];
  payouts: Payout[];
};

type MyAgent = { is_agent: false } | ActiveAgent;

const AGENT_KEY = "/referrals/agent/";
/** A card's body: `Card` itself carries no padding. */
const BODY = "px-4 pb-4 pt-3 sm:px-5";

export default function AgentPage() {
  const { data, error, mutate } = useSWR<MyAgent>(AGENT_KEY);
  const toast = useToast();
  const [dialog, setDialog] = React.useState<"request" | "edit" | null>(null);

  if (error) return <Alert tone="danger">Could not load your agent page. Refresh to try again.</Alert>;
  if (!data) return <Skeleton className="h-48" />;

  if (!data.is_agent) {
    return (
      <div className="space-y-6">
        <h1 className="text-title text-ink">Agent</h1>
        <EmptyState
          title="You are not an agent yet"
          description="Agents earn commission when the customers they bring buy numbers. Message support if you would like to become one."
        />
      </div>
    );
  }

  const rate = Number.parseFloat(data.commission_percent);

  async function copy() {
    if (!data?.is_agent) return;
    try {
      await navigator.clipboard.writeText(data.share_url);
      toast.success("Link copied");
    } catch {
      toast.error("Could not copy. Select the link and copy it yourself.");
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-title text-ink">Agent</h1>
        <p className="mt-1 text-sm text-ink-muted">
          You earn {rate}% of our profit on every number your customers buy. A purchase that is refunded
          earns nothing, and promotional credit does not count.
        </p>
      </div>

      {data.is_active ? null : (
        <Alert tone="warn" title="Your agent account is paused">
          Purchases made while it is paused earn no commission. Message support to resume.
        </Alert>
      )}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <MetricTile label="Owed to you" value={cedis(data.balance)} sublabel="Paid by mobile money" />
        <MetricTile label="Earned so far" value={cedis(data.earned)} sublabel={`${data.sales} purchases`} />
        <MetricTile label="Paid out" value={cedis(data.paid)} />
        <MetricTile label="Your customers" value={data.customers} sublabel="Signed up with your link" />
      </div>

      <Card>
        <CardHeader
          title="Your link"
          description="Everyone who signs up with this link, or types your code when signing up, becomes your customer for good."
        />
        <div className={BODY}>
          <div className="flex flex-col gap-2 sm:flex-row">
            <div className="flex-1">
              <Input readOnly value={data.share_url} aria-label="Your agent link" onFocus={(e) => e.target.select()} />
            </div>
            <Button onClick={copy}>Copy link</Button>
          </div>
          <p className="mt-2 text-caption text-ink-muted">
            Your code: <span className="font-semibold text-ink">{data.code}</span>
          </p>
        </div>
      </Card>

      <Card>
        <CardHeader
          title="Get paid"
          description={
            data.payout_requested_at
              ? `You asked for a payout on ${formatDate(data.payout_requested_at)}. We will send it by mobile money.`
              : "Ask for what you are owed and we send it to your mobile money."
          }
        />
        <div className={BODY}>
          <p className="text-sm text-ink-muted">
            Paid to:{" "}
            <span className="font-semibold text-ink">{data.payout_details || "No details added yet"}</span>
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            {data.payout_requested_at ? null : (
              <Button onClick={() => setDialog("request")} disabled={Number.parseFloat(data.balance) <= 0}>
                Request payout
              </Button>
            )}
            <Button variant="secondary" onClick={() => setDialog("edit")}>
              {data.payout_details ? "Edit payout details" : "Add payout details"}
            </Button>
          </div>
        </div>
      </Card>

      <Card>
        <CardHeader title="Commission" description="The latest 50 purchases by your customers." />
        <div className={BODY}>
          <CommissionTable rows={data.commissions} />
        </div>
      </Card>

      <Card>
        <CardHeader title="Payouts" />
        <div className={BODY}>
          <PayoutTable rows={data.payouts} />
        </div>
      </Card>

      {dialog ? (
        <PayoutDetailsDialog
          agent={data}
          requesting={dialog === "request"}
          onClose={() => setDialog(null)}
          onSaved={(saved) => mutate(saved, { revalidate: false })}
        />
      ) : null}
    </div>
  );
}

/** Where to be paid. The same form asks for the payout, or only saves a correction. */
function PayoutDetailsDialog({
  agent,
  requesting,
  onClose,
  onSaved,
}: {
  agent: ActiveAgent;
  requesting: boolean;
  onClose: () => void;
  onSaved: (saved: MyAgent) => Promise<unknown>;
}) {
  const toast = useToast();
  const [phone, setPhone] = React.useState(agent.payout_phone);
  const [name, setName] = React.useState(agent.payout_name);
  const [network, setNetwork] = React.useState(agent.payout_network);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");
  const [fieldErrors, setFieldErrors] = React.useState<Record<string, string>>({});

  const detected = detectNetwork(phone, agent.networks);

  function changePhone(value: string) {
    // A new prefix picks the network again; fixing a later digit keeps the agent's own choice.
    const next = detectNetwork(value, agent.networks);
    if (next && next.value !== detected?.value) setNetwork(next.value);
    setPhone(value);
  }

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setFieldErrors({});
    try {
      const body = { phone, name, ...(network ? { network } : {}) };
      await onSaved(
        requesting ? await api.post<MyAgent>(AGENT_KEY, body) : await api.patch<MyAgent>(AGENT_KEY, body),
      );
      toast.success(requesting ? "Payout requested" : "Payout details saved");
      onClose();
    } catch (caught) {
      const fields = caught instanceof ApiError ? caught.fieldErrors : {};
      setFieldErrors(fields);
      if (!Object.keys(fields).length) {
        setError(caught instanceof ApiError ? caught.message : "Something went wrong. Please try again.");
      }
      setBusy(false);
    }
  }

  return (
    <Dialog
      open
      onClose={onClose}
      title={requesting ? `Request your ${cedis(agent.balance)}` : "Payout details"}
      description="Check the number and name carefully. Mobile money sent to the wrong person is hard to get back."
      footer={
        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" form="payout-details" loading={busy} disabled={!phone || !name.trim()}>
            {requesting ? "Request payout" : "Save"}
          </Button>
        </div>
      }
    >
      <form id="payout-details" onSubmit={save} noValidate className="space-y-4">
        {error ? <Alert tone="danger">{error}</Alert> : null}
        <Field label="Mobile Money number" htmlFor="payout-phone" error={fieldErrors.phone} required>
          <Input
            id="payout-phone"
            type="tel"
            inputMode="tel"
            autoComplete="tel-national"
            value={phone}
            onChange={(e) => changePhone(e.target.value)}
            invalid={Boolean(fieldErrors.phone)}
            placeholder="024 123 4567"
            maxLength={20}
            className="tabular"
          />
        </Field>
        <Field
          label="Network"
          htmlFor="payout-network"
          error={fieldErrors.network}
          hint={
            detected && network === detected.value
              ? "Picked from your number. Change it if you have moved networks."
              : "The network your Mobile Money wallet is on."
          }
          required
        >
          <Select id="payout-network" value={network} onChange={(e) => setNetwork(e.target.value)}>
            <option value="" disabled>
              Choose a network
            </option>
            {agent.networks.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </Select>
        </Field>
        <Field
          label="Name on the wallet"
          htmlFor="payout-name"
          error={fieldErrors.name}
          hint="As it shows when someone sends you money."
          required
        >
          <Input
            id="payout-name"
            autoComplete="name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            invalid={Boolean(fieldErrors.name)}
            maxLength={80}
          />
        </Field>
      </form>
    </Dialog>
  );
}
