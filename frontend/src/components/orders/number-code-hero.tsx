"use client";

import * as React from "react";

import { CheckCircleIcon, CopyIcon } from "@/components/icons";
import { CountryFlag } from "@/components/country-flag";
import { Skeleton, cn } from "@/components/ui/primitives";
import { useToast } from "@/components/ui/toast";
import {
  copyToClipboard,
  countdown,
  groupInternational,
  nationalNumber,
} from "@/lib/format";

const RUNNING = ["NUMBER_ASSIGNED", "WAITING_FOR_CODE"];
const WAITING = ["PROCESSING", ...RUNNING];

/**
 * The order screen's centre: the number to paste, the time it has left, and
 * the code the moment it lands - on the app's navy panel, so it is the first
 * thing the eye finds. Everything it shows comes from the order; it decides
 * nothing.
 */
export function NumberCodeHero({
  serviceName,
  phone,
  dialCode,
  countryCode,
  countryName,
  status,
  secondsLeft,
  totalSeconds,
  code,
  allowed,
  message,
}: {
  serviceName: string;
  phone: string;
  dialCode: string;
  countryCode: string;
  countryName: string;
  status: string;
  secondsLeft: number;
  /** The number's whole life, for the ring; 0 when unknown. */
  totalSeconds: number;
  code: string;
  allowed: boolean;
  message: string;
}) {
  const remaining = useTicking(secondsLeft);
  const running = remaining > 0 && RUNNING.includes(status);
  const ended = !code && !WAITING.includes(status);
  const dial = dialCode.startsWith("+") ? dialCode : `+${dialCode}`;
  const step = code ? 2 : 1;

  return (
    <section
      aria-label={`Your ${serviceName} number and code`}
      className="app-hero dark relative overflow-hidden rounded-3xl text-white shadow-[0_30px_60px_-35px_rgba(5,11,24,0.8)] ring-1 ring-white/5"
    >
      {/* The number */}
      <div className="px-5 pb-5 pt-5 sm:px-7 sm:pt-6">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <p className="flex items-center gap-2 text-caption font-medium text-white/60">
              <CountryFlag code={countryCode} size="sm" />
              {countryName} number for {serviceName}
            </p>
            <StatePill status={status} code={code} running={running} />
          </div>
          {running ? (
            <CountdownRing remaining={remaining} total={totalSeconds} />
          ) : null}
        </div>

        {phone ? (
          <div className="mt-4 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <PhoneNumber phone={phone} dialCode={dialCode} dim={ended} />
            {!ended ? <CopyNumber phone={phone} dialCode={dialCode} /> : null}
          </div>
        ) : (
          <Skeleton className="mt-4 h-10 w-64 max-w-full" />
        )}

        {phone && !ended ? (
          <Steps
            step={step}
            first={`On ${serviceName}, pick ${countryName} (${dial}) and paste the number. Copy leaves out the ${dial}.`}
            second={
              code
                ? "Copy the code below and enter it."
                : "Your code shows up below by itself."
            }
          />
        ) : null}
      </div>

      {/* The code */}
      <div
        className="border-t border-white/10 bg-white/[0.03] px-5 py-5 sm:px-7 sm:py-6"
        aria-live="polite"
      >
        <CodeArea
          code={code}
          allowed={allowed}
          status={status}
          message={message}
          ended={ended}
          countryCode={countryCode}
          countryName={countryName}
        />
      </div>
    </section>
  );
}

/* ------------------------------------------------------------------ */

/** Seconds left, ticking every second between polls. */
function useTicking(seconds: number) {
  const [remaining, setRemaining] = React.useState(seconds);
  React.useEffect(() => setRemaining(seconds), [seconds]);
  React.useEffect(() => {
    if (remaining <= 0) return;
    const timer = window.setInterval(
      () => setRemaining((value) => Math.max(0, value - 1)),
      1000,
    );
    return () => window.clearInterval(timer);
  }, [remaining]);
  return remaining;
}

function StatePill({
  status,
  code,
  running,
}: {
  status: string;
  code: string;
  running: boolean;
}) {
  const [label, tone] = code
    ? ["Code received", "leaf"]
    : status === "PROCESSING"
      ? ["Getting your number", "aqua"]
      : running
        ? ["Waiting for SMS", "aqua"]
        : WAITING.includes(status)
          ? ["Time is up", "muted"]
          : ["Number closed", "muted"];
  const live = tone !== "muted" && !code;
  return (
    <span
      className={cn(
        "mt-2 inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-2xs font-semibold uppercase tracking-wider",
        tone === "leaf" && "bg-leaf/15 text-leaf-light",
        tone === "aqua" && "bg-aqua/15 text-aqua",
        tone === "muted" && "bg-white/8 text-white/55",
      )}
    >
      {code ? (
        <CheckCircleIcon className="h-3.5 w-3.5" />
      ) : (
        <span className="relative flex h-1.5 w-1.5" aria-hidden>
          {live ? (
            <span className="absolute inline-flex h-full w-full animate-pulse-ring rounded-full bg-current" />
          ) : null}
          <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-current" />
        </span>
      )}
      {label}
    </span>
  );
}

function CountdownRing({
  remaining,
  total,
}: {
  remaining: number;
  total: number;
}) {
  const urgent = remaining < 120;
  const radius = 26;
  const circumference = 2 * Math.PI * radius;
  const share = total > 0 ? Math.min(1, Math.max(0, remaining / total)) : 1;
  return (
    <div
      role="timer"
      aria-label={`${countdown(remaining)} left`}
      className="relative h-16 w-16 shrink-0"
    >
      <svg viewBox="0 0 64 64" className="h-16 w-16 -rotate-90" aria-hidden>
        <circle
          cx="32"
          cy="32"
          r={radius}
          fill="none"
          strokeWidth="5"
          className="stroke-white/10"
        />
        <circle
          cx="32"
          cy="32"
          r={radius}
          fill="none"
          strokeWidth="5"
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={circumference * (1 - share)}
          className={cn(
            "transition-[stroke-dashoffset] duration-1000 ease-linear",
            urgent ? "stroke-gold-300" : "stroke-aqua",
          )}
        />
      </svg>
      <span className="absolute inset-0 flex flex-col items-center justify-center leading-none">
        <span
          className={cn(
            "tabular text-sm font-bold",
            urgent ? "text-gold-300" : "text-white",
          )}
        >
          {countdown(remaining)}
        </span>
        <span className="mt-0.5 text-[0.6rem] font-medium uppercase tracking-wider text-white/50">
          left
        </span>
      </span>
    </div>
  );
}

/** "+1" quiet, the digits loud: the part people type is the part they see. */
function PhoneNumber({
  phone,
  dialCode,
  dim,
}: {
  phone: string;
  dialCode: string;
  dim: boolean;
}) {
  const grouped = groupInternational(phone, dialCode);
  const dial = `+${dialCode.replace(/\D/g, "")}`;
  const rest = grouped.startsWith(dial)
    ? grouped.slice(dial.length).trim()
    : grouped;
  return (
    <p
      className={cn(
        "tabular select-all text-[1.75rem] font-bold leading-tight tracking-tight sm:text-[2.25rem]",
        dim ? "text-white/45" : "text-white",
      )}
    >
      {rest !== grouped ? (
        <span className="mr-2 font-semibold text-white/45">{dial}</span>
      ) : null}
      {rest}
    </p>
  );
}

function useCopy(what: string) {
  const toast = useToast();
  const [copied, setCopied] = React.useState(false);
  async function copy(text: string) {
    if (await copyToClipboard(text)) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } else {
      toast.error("Could not copy", `Select the ${what} and copy it manually.`);
    }
  }
  return { copied, copy };
}

function CopyNumber({ phone, dialCode }: { phone: string; dialCode: string }) {
  const { copied, copy } = useCopy("number");
  return (
    <button
      type="button"
      // The national digits: sign-up forms take the country from their own
      // picker and reject a pasted "+1".
      onClick={() => copy(nationalNumber(phone, dialCode) || phone)}
      className={cn(
        "inline-flex h-11 shrink-0 items-center justify-center gap-2 rounded-xl px-4 text-sm font-semibold ring-1 transition-colors",
        "focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-aqua",
        copied
          ? "bg-leaf/20 text-leaf-light ring-leaf/40"
          : "bg-white/10 text-white ring-white/15 hover:bg-white/15",
      )}
    >
      {copied ? (
        <CheckCircleIcon className="h-4 w-4" />
      ) : (
        <CopyIcon className="h-4 w-4" />
      )}
      {copied ? "Number copied" : "Copy number"}
    </button>
  );
}

function Steps({
  step,
  first,
  second,
}: {
  step: 1 | 2;
  first: string;
  second: string;
}) {
  const items = [first, second];
  return (
    <ol className="mt-5 grid gap-2 sm:grid-cols-2">
      {items.map((text, index) => {
        const number = index + 1;
        const done = number < step;
        const current = number === step;
        return (
          <li
            key={number}
            className={cn(
              "flex items-start gap-2.5 rounded-2xl p-3 text-caption ring-1",
              current
                ? "bg-white/8 text-white/85 ring-white/15"
                : "bg-transparent text-white/50 ring-white/8",
            )}
          >
            <span
              className={cn(
                "flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-2xs font-bold",
                done
                  ? "bg-leaf text-navy"
                  : current
                    ? "bg-aqua text-navy"
                    : "bg-white/10 text-white/60",
              )}
              aria-hidden
            >
              {done ? "✓" : number}
            </span>
            <span>
              <span className="sr-only">
                Step {number}
                {done ? " (done)" : ""}:{" "}
              </span>
              {text}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

/** One tile per character for a short code; plain text for anything else. */
function codeTiles(code: string): string[] | null {
  return /^[A-Za-z0-9]{3,10}$/.test(code) ? code.split("") : null;
}

function CodeArea({
  code,
  allowed,
  status,
  message,
  ended,
  countryCode,
  countryName,
}: {
  code: string;
  allowed: boolean;
  status: string;
  message: string;
  ended: boolean;
  countryCode: string;
  countryName: string;
}) {
  const { copied, copy } = useCopy("code");

  if (!allowed) {
    return (
      <>
        <p className="text-caption font-medium text-white/60">
          Verification code
        </p>
        <p className="mt-2 text-sm text-white/70">
          Our agreement with this provider does not permit relaying the message
          contents. The order status shows when a verification message has been
          delivered.
        </p>
      </>
    );
  }

  if (code) {
    const tiles = codeTiles(code);
    return (
      <>
        <p className="text-caption font-medium text-leaf-light">
          Your verification code
        </p>
        <div className="mt-3 flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          {tiles ? (
            <p
              className="flex flex-wrap gap-1.5 sm:gap-2"
              aria-label={`Code ${code}`}
            >
              {tiles.map((char, index) => (
                <span
                  key={index}
                  aria-hidden
                  className="code rise-in flex h-14 w-11 items-center justify-center rounded-xl bg-white text-2xl font-bold text-navy shadow-[0_8px_20px_-10px_rgba(32,178,107,0.9)] ring-2 ring-leaf/60 sm:h-16 sm:w-12 sm:text-3xl"
                  style={{ animationDelay: `${index * 60}ms` }}
                >
                  {char}
                </span>
              ))}
            </p>
          ) : (
            <p className="code select-all text-3xl font-bold tracking-widest text-white">
              {code}
            </p>
          )}
          <button
            type="button"
            onClick={() => copy(code)}
            className={cn(
              "inline-flex h-12 shrink-0 items-center justify-center gap-2 rounded-xl px-5 text-sm font-bold transition-colors",
              "focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-white",
              copied
                ? "bg-leaf-light text-navy"
                : "bg-leaf text-navy hover:bg-leaf-light",
            )}
          >
            {copied ? (
              <CheckCircleIcon className="h-4 w-4" />
            ) : (
              <CopyIcon className="h-4 w-4" />
            )}
            {copied ? "Code copied" : "Copy code"}
          </button>
        </div>
        {message ? (
          <div className="mt-4 rounded-2xl bg-white/6 p-3.5 ring-1 ring-white/10">
            <p className="text-2xs font-semibold uppercase tracking-wider text-white/45">
              Full message
            </p>
            <p className="mt-1 text-sm text-white/80">{message}</p>
          </div>
        ) : null}
      </>
    );
  }

  if (ended) {
    return (
      <>
        <p className="text-caption font-medium text-white/60">
          Verification code
        </p>
        <p className="mt-2 text-sm text-white/70">
          No verification code was received for this number.
        </p>
      </>
    );
  }

  return (
    <>
      <p className="text-caption font-medium text-white/60">
        Verification code
      </p>
      <div className="mt-3 flex gap-1.5 sm:gap-2" aria-hidden>
        {Array.from({ length: 6 }).map((_, index) => (
          <span
            key={index}
            className="relative flex h-14 w-11 items-center justify-center overflow-hidden rounded-xl border-2 border-dashed border-white/15 sm:h-16 sm:w-12"
          >
            <span
              className="h-1.5 w-1.5 animate-pulse rounded-full bg-aqua/70"
              style={{ animationDelay: `${index * 150}ms` }}
            />
          </span>
        ))}
      </div>
      <p className="mt-3 text-sm text-white/70">
        {status === "PROCESSING"
          ? "Reserving your number. This takes a few seconds."
          : "Waiting for the SMS. The code appears here the moment it arrives - keep this page open, or come back to it from Orders."}
      </p>
      {status !== "PROCESSING" && countryCode && countryCode !== "GH" ? (
        // 5SIM's own advice: many apps only text a number when the sign-up
        // seems to come from that number's country.
        <p className="mt-2 text-caption leading-relaxed text-white/60">
          <span className="font-semibold text-white/80">Tip:</span> many apps only send the code
          when you seem to be in {countryName || "the number's country"}. Turn on a VPN set to{" "}
          {countryName || "that country"}, then ask the app to send the code again.
        </p>
      ) : null}
    </>
  );
}
