"use client";

import * as React from "react";

import { CountryFlag } from "@/components/country-flag";
import { Dialog } from "@/components/ui/dialog";
import { cn } from "@/components/ui/primitives";

export type PickerCountry = {
  code: string;
  name: string;
  /** A second line: the price, or why it can't be bought. */
  note?: string;
  /** Out of stock or not offered: still choosable, shown quieter. */
  muted?: boolean;
};

/** How many countries show as one-tap buttons; the rest are in the list. */
const QUICK = 4;

/**
 * Choosing a country, for 2 countries or 150.
 *
 * The first few (in the shop's own order, so the owner decides which lead)
 * are one-tap buttons, plus the chosen one if it came from the list. Every
 * country is in a searchable list behind "More countries": in a dialog on the
 * shop panel (which clips anything that overflows it), in place inside the
 * buy dialog, where a second dialog would be one too many.
 */
export function CountryPicker({
  countries,
  value,
  onChange,
  tone = "light",
}: {
  countries: PickerCountry[];
  value: string;
  onChange: (code: string) => void;
  /** "dark" on the navy shop panel; "light" on a white card or dialog. */
  tone?: "dark" | "light";
}) {
  const [open, setOpen] = React.useState(false);
  const [search, setSearch] = React.useState("");
  const listId = React.useId();
  const dark = tone === "dark";

  const quick = countries.slice(0, QUICK);
  const chosen = countries.find((entry) => entry.code === value);
  // A country picked from the list joins the buttons; none of the usual ones leave.
  if (chosen && !quick.some((entry) => entry.code === value)) quick.push(chosen);
  const more = countries.length - quick.length;

  const needle = search.trim().toLowerCase();
  const shown = needle
    ? countries.filter(
        (entry) => entry.name.toLowerCase().includes(needle) || entry.code.toLowerCase() === needle,
      )
    : countries;

  function close() {
    setOpen(false);
    setSearch("");
  }

  function choose(code: string) {
    onChange(code);
    close();
  }

  const list = (
    <div id={listId} className="overflow-hidden rounded-lg border border-line bg-surface text-ink">
      <div className="border-b border-line p-2">
        <input
          type="search"
          autoFocus
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder={`Search ${countries.length} countries`}
          aria-label="Search countries"
          className="h-10 w-full rounded-md border border-line bg-surface px-3 text-sm text-ink placeholder:text-ink-subtle focus:border-brand-500 focus:outline-hidden focus:ring-2 focus:ring-brand-500/30"
        />
      </div>
      <ul className="max-h-72 overflow-y-auto py-1" role="listbox" aria-label="All countries">
        {shown.length === 0 ? (
          <li className="px-3 py-4 text-center text-caption text-ink-muted">
            No country matches &ldquo;{search}&rdquo;.
          </li>
        ) : (
          shown.map((entry) => {
            const selected = entry.code === value;
            return (
              <li key={entry.code} role="option" aria-selected={selected}>
                <button
                  type="button"
                  onClick={() => choose(entry.code)}
                  className={cn(
                    "flex w-full items-center gap-3 px-3 py-2.5 text-left text-sm hover:bg-sunken",
                    selected && "bg-brand-50",
                  )}
                >
                  <CountryFlag code={entry.code} size="sm" />
                  <span className={cn("min-w-0 flex-1 truncate font-medium", entry.muted && "text-ink-muted")}>
                    {entry.name}
                  </span>
                  {entry.note ? (
                    <span className={cn("tabular shrink-0 text-caption", entry.muted ? "text-ink-subtle" : "text-ink-soft")}>
                      {entry.note}
                    </span>
                  ) : null}
                  {selected ? (
                    <span className="shrink-0 text-brand-600" aria-hidden>
                      ✓
                    </span>
                  ) : null}
                </button>
              </li>
            );
          })
        )}
      </ul>
    </div>
  );

  return (
    <div className="min-w-0">
      <div className={cn("gap-2", dark ? "flex flex-wrap" : "grid grid-cols-2")} role="radiogroup" aria-label="Country">
        {quick.map((entry) => {
          const selected = entry.code === value;
          return (
            <button
              key={entry.code}
              type="button"
              role="radio"
              aria-checked={selected}
              onClick={() => choose(entry.code)}
              className={cn(
                "transition-colors",
                dark
                  ? cn(
                      "flex h-10 shrink-0 items-center gap-2 whitespace-nowrap rounded-full border px-4 text-sm font-semibold",
                      selected
                        ? "border-white bg-white text-navy shadow-sm"
                        : "border-white/20 bg-white/10 text-white/85 hover:border-white/40 hover:bg-white/15 hover:text-white",
                    )
                  : cn(
                      "flex min-h-14 min-w-0 flex-col items-start justify-center rounded-lg border px-3 py-2 text-left",
                      selected
                        ? "border-brand-600 bg-brand-50 ring-1 ring-brand-600"
                        : "border-line hover:border-line-strong hover:bg-sunken",
                    ),
              )}
            >
              <span className={cn("flex min-w-0 max-w-full items-center gap-2", !dark && "text-sm font-medium text-ink")}>
                <CountryFlag code={entry.code} size="sm" />
                <span className="truncate">{entry.name}</span>
              </span>
              {!dark && entry.note ? (
                <span className={cn("tabular mt-0.5 text-caption", entry.muted ? "text-ink-subtle" : "text-ink-muted")}>
                  {entry.note}
                </span>
              ) : null}
            </button>
          );
        })}

        {more > 0 ? (
          <button
            type="button"
            aria-expanded={open}
            aria-controls={listId}
            onClick={() => (open ? close() : setOpen(true))}
            className={cn(
              "font-semibold transition-colors",
              dark
                ? "flex h-10 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-dashed border-white/35 px-4 text-sm text-white hover:bg-white/10"
                : "col-span-2 flex h-11 items-center justify-center gap-1.5 rounded-lg border border-dashed border-line-strong text-sm text-brand-700 hover:bg-sunken",
            )}
          >
            {open && !dark ? "Close list" : `More countries (${more})`}
            <Chevron open={open && !dark} />
          </button>
        ) : null}
      </div>

      {open && !dark ? <div className="mt-2 shadow-lg">{list}</div> : null}
      {dark ? (
        <Dialog open={open} onClose={close} title="Choose a country">
          {list}
        </Dialog>
      ) : null}
    </div>
  );
}

function Chevron({ open }: { open: boolean }) {
  return (
    <svg viewBox="0 0 16 16" aria-hidden className={cn("h-3.5 w-3.5 transition-transform", open && "rotate-180")}>
      <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" />
    </svg>
  );
}
