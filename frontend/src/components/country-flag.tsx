import { cn } from "@/components/ui/primitives";

/**
 * Country flags, as small images from /public/flags.
 *
 * Emoji flags are not flags on Windows - Chrome there draws the two regional
 * letters instead, so the marketplace read "us United States". The files are
 * the 3:2 flags of country-flag-icons (MIT, licence in /public/flags), one per
 * country the shop sells; a country without a file falls back to its code in
 * a quiet chip. Served by us, so no third-party image host and no CSP change.
 * Decorative: the country name is always written next to it, so screen
 * readers skip the flag.
 */

/** Every country with a file in /public/flags (the shop's MARKETPLACE_COUNTRIES). */
const HAS_FLAG = new Set(
  (
    "US,GH,NG,GB,AF,AL,DZ,AO,AG,AR,AM,AW,AU,AT,AZ,BS,BH,BD,BB,BE,BZ,BJ,BT,BO,BA,BW,BR,BG,BF,BI," +
    "KH,CM,CA,CV,TD,CL,CO,KM,CG,CR,HR,CY,CZ,DK,DJ,DO,TL,EC,EG,GQ,EE,ET,FI,FR,GA,GM,GE,DE,GR,GP," +
    "GT,GN,GW,GY,HT,HN,HK,HU,IN,ID,IE,IL,IT,CI,JM,JO,KZ,KE,KW,KG,LA,LV,LS,LR,LT,LU,MO,MG,MW,MY," +
    "MV,MR,MU,MX,MD,MN,ME,MA,MZ,NA,NP,NL,NC,NI,MK,NO,OM,PK,PA,PG,PY,PE,PH,PL,PT,PR,SC,RE,RO,RW," +
    "KN,LC,VC,SV,WS,SA,SN,RS,SL,SK,SI,SB,ZA,ES,LK,SR,SZ,SE,TW,TJ,TZ,TH,TG,TT,TN,TM,UG,UY,UZ,VE," +
    "VN,ZM," +
    // Added with HeroSMS (10 Dec 2026).
    "AE,AI,BN,CD,KY,CF,CN,DM,FJ,GF,GI,GD,IS,JP,XK,LB,LI,ML,MT,MC,MS,MM,NZ,NE,NU,PS,QA,ST,SG,CH," +
    "TR,UA,ZW"
  ).split(","),
);

export function CountryFlag({
  code,
  className,
  size = "md",
}: {
  code: string | null | undefined;
  className?: string;
  /** md 24x16 for pickers; sm 20x14 inline beside text. */
  size?: "sm" | "md";
}) {
  const key = (code ?? "").toUpperCase();
  if (!HAS_FLAG.has(key)) {
    return key ? (
      <span
        aria-hidden
        className={cn(
          "inline-flex h-4 min-w-6 items-center justify-center rounded-xs border border-line px-0.5 text-2xs font-semibold text-ink-muted",
          className,
        )}
      >
        {key}
      </span>
    ) : null;
  }
  return (
    // eslint-disable-next-line @next/next/no-img-element -- a 1 KB static SVG; next/image adds nothing
    <img
      src={`/flags/${key}.svg`}
      alt=""
      aria-hidden
      loading="lazy"
      width={size === "sm" ? 20 : 24}
      height={size === "sm" ? 14 : 16}
      className={cn(
        "inline-block shrink-0 overflow-hidden rounded-xs object-cover ring-1 ring-ink/10",
        size === "sm" ? "h-3.5 w-5" : "h-4 w-6",
        className,
      )}
    />
  );
}
