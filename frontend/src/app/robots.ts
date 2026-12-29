import type { MetadataRoute } from "next";

const SITE_URL = process.env.NEXT_PUBLIC_SITE_ORIGIN || "https://www.getverifygh.com";

/**
 * /robots.txt. Cloudflare's managed robots.txt adds its content-signal lines
 * in front of this; what we add is where the sitemap is, and the emailed-link
 * pages to stay out of. Signed-in screens are not blocked here: a crawler has to
 * open them to see their noindex header (next.config.mjs), and Google listed
 * /wallet/deposit while it was blocked.
 */
export default function robots(): MetadataRoute.Robots {
  return {
    rules: {
      userAgent: "*",
      allow: "/",
      disallow: ["/verify-email", "/reset-password"],
    },
    sitemap: `${SITE_URL}/sitemap.xml`,
    host: SITE_URL,
  };
}
