"use client";

import * as React from "react";

import { Input, cn } from "@/components/ui/primitives";
import { cedis } from "@/lib/format";
import type { NumberOptions } from "@/lib/types";

export type NumberChoice = { areaCodes: string[]; carriers: string[] };

export const ANY_NUMBER: NumberChoice = { areaCodes: [], carriers: [] };

/** The server's limit (orders.services.MAX_AREA_CODES). */
const MAX_AREA_CODES = 50;

/**
 * State / area code and carrier, out in the open on the buy screen.
 *
 * "Any" is the default and the cheapest. A whole state can be picked in one
 * tap (all of its area codes), or single area codes. The price shown comes
 * from the quote endpoint; this only collects the choice.
 */
export function NumberOptionsPicker({
  options,
  value,
  onChange,
  extra,
  disabled,
}: {
  options: NumberOptions;
  value: NumberChoice;
  onChange: (next: NumberChoice) => void;
  /** What the choice adds to the price, from the quote; null while unknown. */
  extra: number | null;
  disabled?: boolean;
}) {
  const [browsing, setBrowsing] = React.useState(false);
  const [search, setSearch] = React.useState("");

  const states = React.useMemo(() => {
    const byState = new Map<string, string[]>();
    for (const row of options.area_codes) {
      const list = byState.get(row.state) ?? [];
      list.push(row.code);
      byState.set(row.state, list);
    }
    return [...byState.entries()]
      .map(([state, codes]) => ({ state, codes: codes.sort() }))
      .sort((a, b) => a.state.localeCompare(b.state));
  }, [options.area_codes]);

  const stateOf = React.useMemo(
    () => new Map(options.area_codes.map((row) => [row.code, row.state])),
    [options.area_codes],
  );

  const needle = search.trim().toLowerCase();
  const shown = needle
    ? states.filter(
        (entry) =>
          entry.state.toLowerCase().includes(needle) ||
          entry.codes.some((code) => code.startsWith(needle)),
      )
    : states;

  const picked = new Set(value.areaCodes);
  const full = value.areaCodes.length >= MAX_AREA_CODES;

  function setCodes(codes: string[]) {
    onChange({ ...value, areaCodes: [...new Set(codes)].sort().slice(0, MAX_AREA_CODES) });
  }

  function toggleCode(code: string) {
    setCodes(picked.has(code) ? value.areaCodes.filter((c) => c !== code) : [...value.areaCodes, code]);
  }

  function toggleState(codes: string[]) {
    const all = codes.every((code) => picked.has(code));
    setCodes(all ? value.areaCodes.filter((c) => !codes.includes(c)) : [...value.areaCodes, ...codes]);
  }

  function toggleCarrier(code: string) {
    const carriers = value.carriers.includes(code)
      ? value.carriers.filter((c) => c !== code)
      : [...value.carriers, code];
    // All three is the same as any, at a higher price: treat it as any.
    onChange({ ...value, carriers: carriers.length === options.carriers.length ? [] : carriers });
  }

  // "New Jersey: 201, 551 · New York: 212"
  const summary = React.useMemo(() => {
    const groups = new Map<string, string[]>();
    for (const code of value.areaCodes) {
      const state = stateOf.get(code) ?? "Area code";
      groups.set(state, [...(groups.get(state) ?? []), code]);
    }
    return [...groups.entries()];
  }, [value.areaCodes, stateOf]);

  const chosen = value.areaCodes.length > 0 || value.carriers.length > 0;

  return (
    <fieldset disabled={disabled} className="rounded-lg border border-brand-200 bg-brand-50/40 p-3.5">
      <legend className="sr-only">Choose your number</legend>
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-label text-ink">Choose your number&apos;s state and carrier</p>
          <p className="mt-0.5 text-caption text-ink-muted">
            Optional. Leave on &ldquo;Any&rdquo; for the lowest price.
          </p>
        </div>
        {chosen ? (
          <button
            type="button"
            className="shrink-0 text-caption font-medium text-brand-700 underline"
            onClick={() => onChange(ANY_NUMBER)}
          >
            Reset to Any
          </button>
        ) : null}
      </div>

      {/* State / area code */}
      <div className="mt-3">
        <p className="mb-1.5 text-caption font-medium text-ink-soft">State / area code</p>
        {options.area_codes.length === 0 ? (
          <p className="text-caption text-ink-muted">Area codes can&apos;t be loaded right now.</p>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-1.5">
              {summary.length === 0 ? (
                <Chip selected onClick={() => setBrowsing((open) => !open)}>
                  Any state
                </Chip>
              ) : (
                summary.map(([state, codes]) => (
                  <span
                    key={state}
                    className="inline-flex items-center gap-1 rounded-full bg-brand-600 py-1 pl-3 pr-1.5 text-caption font-medium text-white"
                  >
                    {state}: {codes.join(", ")}
                    <button
                      type="button"
                      aria-label={`Remove ${state}`}
                      className="rounded-full px-1 hover:bg-brand-700"
                      onClick={() => setCodes(value.areaCodes.filter((c) => !codes.includes(c)))}
                    >
                      ×
                    </button>
                  </span>
                ))
              )}
              <button
                type="button"
                aria-expanded={browsing}
                onClick={() => setBrowsing((open) => !open)}
                className="rounded-full border border-brand-600 px-3 py-1 text-caption font-medium text-brand-700 hover:bg-brand-50"
              >
                {browsing ? "Done" : summary.length ? "Change" : "Pick a state or area code"}
              </button>
            </div>

            {browsing ? (
              <div className="mt-2 rounded-lg border border-line bg-surface">
                <div className="border-b border-line p-2">
                  <Input
                    value={search}
                    onChange={(event) => setSearch(event.target.value)}
                    placeholder="Search a state or area code, e.g. Texas or 212"
                    aria-label="Search a state or area code"
                    className="h-9"
                    inputMode="search"
                  />
                </div>
                <ul className="max-h-60 divide-y divide-line overflow-y-auto">
                  {shown.length === 0 ? (
                    <li className="px-3 py-4 text-center text-caption text-ink-muted">
                      No state or area code matches &ldquo;{search}&rdquo;.
                    </li>
                  ) : (
                    shown.map(({ state, codes }) => {
                      const all = codes.every((code) => picked.has(code));
                      const fits = all || value.areaCodes.length + codes.filter((c) => !picked.has(c)).length <= MAX_AREA_CODES;
                      return (
                        <li key={state} className="px-3 py-2">
                          <label className="flex cursor-pointer items-center gap-2 text-sm font-medium text-ink">
                            <input
                              type="checkbox"
                              className="h-4 w-4 rounded border-line-strong text-brand-600"
                              checked={all}
                              disabled={!fits}
                              onChange={() => toggleState(codes)}
                            />
                            {state}
                            <span className="text-caption font-normal text-ink-muted">
                              {all ? "whole state" : `${codes.length} area code${codes.length === 1 ? "" : "s"}`}
                            </span>
                          </label>
                          <div className="mt-1.5 flex flex-wrap gap-1.5 pl-6">
                            {codes.map((code) => (
                              <Chip
                                key={code}
                                small
                                selected={picked.has(code)}
                                disabled={!picked.has(code) && full}
                                onClick={() => toggleCode(code)}
                              >
                                {code}
                              </Chip>
                            ))}
                          </div>
                        </li>
                      );
                    })
                  )}
                </ul>
                {full ? (
                  <p className="border-t border-line px-3 py-2 text-caption text-warn-700">
                    You can pick up to {MAX_AREA_CODES} area codes.
                  </p>
                ) : null}
              </div>
            ) : null}
          </>
        )}
      </div>

      {/* Carrier */}
      {options.carriers.length ? (
        <div className="mt-3">
          <p className="mb-1.5 text-caption font-medium text-ink-soft">Carrier</p>
          <div className="flex flex-wrap gap-1.5">
            <Chip selected={value.carriers.length === 0} onClick={() => onChange({ ...value, carriers: [] })}>
              Any
            </Chip>
            {options.carriers.map((carrier) => (
              <Chip
                key={carrier.code}
                selected={value.carriers.includes(carrier.code)}
                onClick={() => toggleCarrier(carrier.code)}
              >
                {carrier.name}
              </Chip>
            ))}
          </div>
        </div>
      ) : null}

      {chosen ? (
        <p className="mt-3 text-caption text-ink-soft">
          {extra === null
            ? "Working out the price for your choice..."
            : extra > 0
              ? `Your choice adds ${cedis(extra.toFixed(2))} to the price.`
              : "Your choice costs nothing extra."}{" "}
          If no matching number is free, you get your money back and can try another.
        </p>
      ) : null}
    </fieldset>
  );
}

function Chip({
  selected,
  small,
  disabled,
  onClick,
  children,
}: {
  selected: boolean;
  small?: boolean;
  disabled?: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      disabled={disabled}
      onClick={onClick}
      className={cn(
        "tabular rounded-full border font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-40",
        small ? "px-2.5 py-0.5 text-caption" : "px-3 py-1 text-caption",
        selected
          ? "border-brand-600 bg-brand-600 text-white"
          : "border-line-strong bg-surface text-ink-soft hover:border-brand-500",
      )}
    >
      {children}
    </button>
  );
}
