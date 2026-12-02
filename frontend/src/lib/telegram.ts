/**
 * Support lives on Telegram. One place for the account, so every link opens a
 * direct chat with the same support DM.
 */

export const TELEGRAM_USERNAME = (process.env.NEXT_PUBLIC_TELEGRAM_USERNAME || "Getverifygh")
  .replace(/^@/, "")
  .trim();

/** A link that opens our DM, with an optional draft. Nothing about the customer goes in it. */
export function telegramLink(draft?: string): string {
  const base = `https://t.me/${TELEGRAM_USERNAME}`;
  return draft ? `${base}?text=${encodeURIComponent(draft)}` : base;
}

/** The draft for a customer asking to top up by hand while top-ups are paused. */
export const MANUAL_DEPOSIT_DRAFT = "Hi VerifyGH, I'd like to make a manual deposit.";
