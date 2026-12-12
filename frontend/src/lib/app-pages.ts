/**
 * The public "US number for <app>" pages (/us-number/<slug>): one per app
 * people buy most, written for the searches that bring them.
 *
 * Everything here must stay true of the product: prices are read live from the
 * marketplace, never written down here.
 */

export type AppPage = {
  /** Catalogue slug, also the URL segment and the buy link's ?service=. */
  slug: string;
  /** How people say it in a search. */
  name: string;
  /** What the number is for, in a phrase ("create a WhatsApp account"). */
  purpose: string;
  /** Why people in Ghana want a US number for this app: the page's own words, so it is not a copy of the others. */
  about: string[];
  /** Advice specific to this app, shown before the general FAQ. */
  tips: string[];
  /** One question people ask about this app in particular. */
  faq: { q: string; a: string };
};

export const APP_PAGES: AppPage[] = [
  {
    slug: "whatsapp",
    name: "WhatsApp",
    purpose: "create a WhatsApp or WhatsApp Business account",
    about: [
      "Many people in Ghana keep a second WhatsApp for business, for selling online, or to keep their personal number private from customers and group chats. A US number lets you open that second account on the same phone using WhatsApp Business, without buying another SIM card.",
      "It also helps when you have lost your Ghana SIM or moved abroad and need a fresh WhatsApp. The number only has to receive the one SMS code that WhatsApp sends when you register."
    ],
    tips: [
      "When WhatsApp asks how to verify, choose SMS. These numbers cannot take calls.",
      "Once you are in, add a passkey, add your email and turn on two-step verification (Settings → Account), so you can always get back in without an SMS.",
    ],
    faq: {
      q: "Can I use it for WhatsApp Business?",
      a: "Yes. WhatsApp Business verifies a number the same way as WhatsApp, with an SMS code.",
    },
  },
  {
    slug: "telegram",
    name: "Telegram",
    purpose: "create a Telegram account",
    about: [
      "Telegram is popular in Ghana for crypto and trading groups, betting tips channels and study groups, where your phone number can be seen by strangers. Signing up with a US number keeps your MTN, Telecel or AT number out of those groups.",
      "Telegram only asks for the SMS when you first register or sign in on a new device, so a one-time US number is usually all you need."
    ],
    tips: [
      "If Telegram says the code was sent to the Telegram app, or offers to call you, that number already has a Telegram account and no SMS will come. Cancel for a full refund and buy a new number.",
      "Once you are in, set a cloud password: Settings → Privacy and Security → Two-Step Verification.",
    ],
    faq: {
      q: "Why did Telegram send the code to the app instead of by SMS?",
      a: "That happens when the number is already on Telegram. Cancel the order for a full refund and try a new number.",
    },
  },
  {
    slug: "tiktok",
    name: "TikTok",
    purpose: "sign up for TikTok or verify your TikTok account",
    about: [
      "Creators in Ghana often want a US TikTok account to reach a US audience, try features that roll out there first, or keep a second account separate from their main one. A US phone number makes the sign-up match the account you are building.",
      "TikTok sends a short SMS code when you sign up or add a phone number. Once it is verified, you can add your email so you are not relying on the number later."
    ],
    tips: [
      "If TikTok says there were too many attempts, wait a while before trying again. A new number straight away usually hits the same limit.",
    ],
    faq: {
      q: "Can I use it for TikTok Shop or a business account?",
      a: "Yes, as long as TikTok asks for an SMS code to verify the phone number.",
    },
  },
  {
    slug: "google",
    name: "Google and Gmail",
    purpose: "create a Gmail or Google account",
    about: [
      "People in Ghana use extra Gmail accounts for school, work, YouTube channels and online businesses, and Google often asks for a phone number after you create a few accounts on one device or network. A US number lets you finish the sign-up without reusing your own number again.",
      "The number is only used to receive Google's verification SMS. Add a recovery email straight after, so the account stays yours."
    ],
    tips: [
      "If Google says the number cannot be used for verification, cancel for a full refund and try a new number.",
      "Add a recovery email to your new Google account straight away, so you are not relying on this number later.",
    ],
    faq: {
      q: "Does it work for YouTube and Google Play?",
      a: "Yes. They use your Google account, so verifying the Google account is all they need.",
    },
  },
  {
    slug: "facebook",
    name: "Facebook",
    purpose: "create or verify a Facebook account",
    about: [
      "Facebook is where many Ghanaian sellers run their pages and Marketplace listings, and a separate account keeps business messages apart from family and friends. A US number lets you verify that account without putting your personal number on it.",
      "Facebook can also ask for a phone number on an existing account after a security check. A US number receives that code the same way."
    ],
    tips: [
      "If you already have a Facebook account, sign in to it rather than creating a new one. New accounts are checked more closely.",
    ],
    faq: {
      q: "Can I use it for Facebook Marketplace or a Page?",
      a: "Yes. Marketplace and Pages use your Facebook account, so verifying the account is what they need.",
    },
  },
  {
    slug: "instagram",
    name: "Instagram",
    purpose: "create or verify an Instagram account",
    about: [
      "Instagram business pages are a big part of selling clothes, food, hair and beauty products in Ghana. A separate Instagram account verified with a US number keeps your shop's sign-in apart from your personal one.",
      "Instagram sends one SMS code to confirm the number. After that you can switch the account to a professional or business profile."
    ],
    tips: [
      "If you already have an Instagram account, sign in to it rather than creating a new one. New accounts are checked more closely.",
    ],
    faq: {
      q: "Can I use it for an Instagram business account?",
      a: "Yes, as long as Instagram asks for an SMS code to verify the phone number.",
    },
  },
  {
    slug: "signal",
    name: "Signal",
    purpose: "create a Signal account",
    about: [
      "Signal is used for private conversations, and it shows your phone number to the people you talk to unless you set a username. Registering with a US number means the people you chat with never see your Ghana number.",
      "Signal only needs the number to receive its registration SMS. Set a PIN afterwards so nobody else can register the account."
    ],
    tips: [
      "Signal may ask you to solve a captcha first. The SMS is only sent after that.",
      "Choose SMS, not a voice call. These numbers cannot take calls.",
      "Once you are in, turn on Registration Lock with a PIN (Settings → Account).",
    ],
    faq: {
      q: "Why hasn't Signal sent the code?",
      a: "Signal only sends the SMS after its captcha is solved. If no code arrives in time, the full price goes back to your wallet automatically.",
    },
  },
  {
    slug: "snapchat",
    name: "Snapchat",
    purpose: "create or verify a Snapchat account",
    about: [
      "Snapchat shares your account with people who have your number in their contacts. Signing up with a US number keeps a second Snapchat away from everyone in your phone book in Ghana.",
      "Snapchat sends a code by SMS to confirm the number when you create the account or change the number on it."
    ],
    tips: [
      "If Snapchat says the number is already in use, cancel for a full refund and try a new number.",
      "Once you are in, add your email and turn on two-factor authentication: Settings → Two-Factor Authentication.",
    ],
    faq: {
      q: "Can I use it for Snapchat+?",
      a: "Yes. Snapchat+ runs on your Snapchat account, so verifying the account is all it needs.",
    },
  },
  {
    slug: "discord",
    name: "Discord",
    purpose: "verify a Discord account",
    about: [
      "Gaming, crypto and study communities on Discord often require a verified phone before you can chat. People in Ghana use a US number to pass that check without linking their personal number to the account.",
      "Discord only asks for the code once. After that, the server lets you in and you can turn on two-factor authentication with an app."
    ],
    tips: [
      "Discord may ask you to solve a captcha first. The SMS is only sent after that.",
      "Once your phone is verified, turn on two-factor authentication with an authenticator app: User Settings → My Account.",
    ],
    faq: {
      q: "Why does Discord ask for a phone number?",
      a: "Some servers only let in members whose phone is verified, and Discord sometimes asks after unusual activity. A US number verifies it the same way.",
    },
  },
  {
    slug: "linkedin",
    name: "LinkedIn",
    purpose: "create or verify a LinkedIn account",
    about: [
      "Ghanaian professionals and job seekers sometimes keep a separate LinkedIn for freelance work or remote job hunting abroad. A US number lets you verify that profile without using your Ghana number twice.",
      "LinkedIn sends the code by SMS. Make your email the main sign-in afterwards, so you never need the number again."
    ],
    tips: [
      "If you already have a LinkedIn account, sign in to it rather than creating a new one. New accounts are checked more closely.",
      "Add your email as the main sign-in on your account, so you are not relying on this number later.",
    ],
    faq: {
      q: "Can I use it for LinkedIn Premium or a company page?",
      a: "Yes. Both run on your LinkedIn account, so verifying the account is what they need.",
    },
  },
  {
    slug: "twitter",
    name: "X (Twitter)",
    purpose: "create or verify an X (Twitter) account",
    about: [
      "On X (Twitter), news, sports and entertainment accounts from Ghana often run a second account for a brand or a campaign. A US number lets you verify it without linking your personal number.",
      "X sends a code by SMS when you add or confirm a phone number. After that, two-factor authentication with an app keeps the account safe."
    ],
    tips: [
      "If you already have an X account, sign in to it rather than creating a new one. New accounts are checked more closely.",
    ],
    faq: {
      q: "Does it work for Twitter as well as X?",
      a: "Yes. Twitter is now called X, and it is the same account.",
    },
  },
  {
    slug: "imo",
    name: "imo",
    purpose: "create an imo account for free calls and chats",
    about: [
      "imo is one of the most used calling apps in Ghana, especially for video calls with family abroad. A second imo account on a US number keeps business or overseas contacts separate from the people who have your Ghana number.",
      "imo checks the number with a one-time SMS code when you sign up, so the number only has to receive that one message."
    ],
    tips: [
      "When imo offers a call to verify, choose SMS instead. These numbers cannot take calls."
    ],
    faq: {
      q: "Can I make calls on imo with this number?",
      a: "Yes. Once the account is verified, imo calls and chats run over the internet, not over the number."
    }
  },
  {
    slug: "viber",
    name: "Viber",
    purpose: "create a Viber account",
    about: [
      "Viber is popular for group chats and cheap calls to family abroad. Registering a second Viber with a US number keeps a work or selling account apart from your personal one in Ghana.",
      "Viber sends an activation code by SMS when you register on a phone. After that, the account works over the internet."
    ],
    tips: [
      "If Viber tries to call you with the code, wait for the SMS option instead. These numbers cannot take calls."
    ],
    faq: {
      q: "Can I use Viber on my computer too?",
      a: "Yes. Once the phone account is active, scan the QR code in Viber for Desktop to link it."
    }
  },
  {
    slug: "wechat",
    name: "WeChat",
    purpose: "register a WeChat account",
    about: [
      "Traders in Ghana who buy goods from China often need WeChat to talk to suppliers, agents and shipping companies. A US number lets you register WeChat without using your Ghana line.",
      "WeChat may also ask an existing WeChat user to scan a QR code to approve your new account. Ask a friend or your supplier to help with that step."
    ],
    tips: [
      "WeChat often asks a friend who already uses WeChat to approve a new account. Have one ready before you buy the number.",
      "Add your email to the account straight after, so you can sign in without an SMS later."
    ],
    faq: {
      q: "Can I use it for WeChat Pay?",
      a: "The number verifies your WeChat account. WeChat Pay has its own identity checks, which a phone number alone does not pass."
    }
  },
  {
    slug: "openai",
    name: "ChatGPT",
    purpose: "verify a ChatGPT or OpenAI account",
    about: [
      "Students, writers and businesses in Ghana use ChatGPT every day, and OpenAI sometimes asks for a phone number when you sign up or use the developer platform. A US number lets you finish that check without using your personal number.",
      "The number only receives OpenAI's verification SMS. Your account still signs in with your email or Google account afterwards."
    ],
    tips: [
      "Sign up with your email or Google account first. Enter the number only when OpenAI asks for phone verification."
    ],
    faq: {
      q: "Does it work for the OpenAI API platform?",
      a: "Yes. The platform verifies a phone number the same way, with an SMS code."
    }
  },
  {
    slug: "microsoft",
    name: "Outlook and Microsoft",
    purpose: "create an Outlook, Hotmail or Microsoft account",
    about: [
      "A Microsoft account gives you Outlook email, Teams, OneDrive and Office, which many schools and offices in Ghana use. Microsoft often asks for a phone number to finish the sign-up.",
      "A US number receives that one code, and you can add your own recovery email afterwards."
    ],
    tips: [
      "Add a recovery email or the Microsoft Authenticator app to the account straight away, so you are not relying on this number later."
    ],
    faq: {
      q: "Does it work for Microsoft Teams and Xbox?",
      a: "Yes. They use your Microsoft account, so verifying the account is all they need."
    }
  },
  {
    slug: "yahoo",
    name: "Yahoo Mail",
    purpose: "create a Yahoo Mail account",
    about: [
      "Yahoo Mail is still used in Ghana for business email and older accounts, and Yahoo asks for a phone number before it creates a new account. A US number lets you finish that step without reusing your own number.",
      "The number only receives Yahoo's sign-up code. Add a recovery email afterwards so the account stays yours."
    ],
    tips: [
      "If Yahoo says the number cannot be used, cancel for a full refund and try a new number."
    ],
    faq: {
      q: "Can I use it for an existing Yahoo account?",
      a: "Yes, if Yahoo asks you to add or confirm a phone number by SMS."
    }
  },
  {
    slug: "apple",
    name: "Apple ID",
    purpose: "create or verify an Apple ID",
    about: [
      "iPhone users in Ghana sometimes want a second Apple ID, for example a US Apple ID to download apps that are not in the Ghana App Store. Apple asks for a phone number to finish creating the account.",
      "A US number receives Apple's verification code. Afterwards, add a trusted number or device you control for two-factor authentication."
    ],
    tips: [
      "Apple uses your phone number for two-factor sign-in. Add your own trusted number or device straight after, or you may be locked out later."
    ],
    faq: {
      q: "Can I use it to change my App Store country?",
      a: "A US Apple ID needs a US phone number to create. Changing the store country also needs a payment method or balance for that country."
    }
  },
  {
    slug: "amazon",
    name: "Amazon",
    purpose: "create or verify an Amazon account",
    about: [
      "People in Ghana shop on Amazon US and ship through forwarding companies, and Amazon asks for a phone number when you create an account or sign in from a new device. A US number keeps the account consistent with US shopping.",
      "The number receives Amazon's one-time code. Add an authenticator app afterwards so you can always sign in."
    ],
    tips: [
      "Turn on two-step verification with an authenticator app (Your Account → Login & security), so you are not relying on this number later."
    ],
    faq: {
      q: "Can I use it for Amazon Seller Central?",
      a: "Seller accounts have their own identity checks. The number verifies the phone step only."
    }
  },
  {
    slug: "threads",
    name: "Threads",
    purpose: "verify a Threads account",
    about: [
      "Threads runs on your Instagram account, and Meta may ask for a phone number when you set it up or after a security check. A US number lets you pass that step without putting your personal number on the account.",
      "Verify the Instagram account first, then open Threads with the same login."
    ],
    tips: [
      "Threads signs in with Instagram. If Instagram is already verified, Threads usually does not ask again."
    ],
    faq: {
      q: "Do I need a separate number for Threads and Instagram?",
      a: "No. Threads uses your Instagram account, so one verified number covers both."
    }
  },
  {
    slug: "reddit",
    name: "Reddit",
    purpose: "verify a Reddit account",
    about: [
      "Some Reddit communities only let in members whose account is verified, and Reddit can ask for a phone number after unusual activity. A US number lets you pass that check without linking your Ghana number.",
      "Reddit sends one SMS code. Add your email to the account too, so you can recover it later."
    ],
    tips: [
      "Add and confirm your email on the account as well, so you can always reset your password."
    ],
    faq: {
      q: "Why does Reddit ask for my phone number?",
      a: "Reddit uses it to cut spam. Verifying a phone helps your posts and comments get through."
    }
  },
];

export const appPage = (slug: string) => APP_PAGES.find((page) => page.slug === slug);
