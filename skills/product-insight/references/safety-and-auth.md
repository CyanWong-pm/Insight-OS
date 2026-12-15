# Safety and authentication

## Authentication levels

| Level | Behavior |
|---|---|
| L0 | Test public product paths without login. |
| L1 | Fill an ordinary email signup only when within the approved task. |
| L2 | Use a dedicated test inbox for OTP; treat the code as a transient secret. |
| L3 | Request human takeover for OAuth, CAPTCHA, device confirmation, or uncertain identity state. |
| L4 | Require explicit approval for payment, publishing, deletion, invitations, or third-party contact. |

Never bypass CAPTCHA, anti-bot controls, paywalls, access controls, or platform rate limits.

## Secret handling

Keep credentials in the host secret store or system keychain. Do not place passwords, OTPs, tokens, cookies, or recovery codes in prompts, evidence, trajectory logs, or ordinary files.

Isolate browser sessions per product. Reuse a session after approved takeover only for that product and case.

## Screenshot privacy

Before storing a screenshot, inspect it for email addresses, phone numbers, tokens, billing details, account identifiers, private documents, and unrelated tabs. Redact or avoid capture. Link the retained image to a concrete experiment step or claim.

## Source compliance

Prefer official APIs when platform terms restrict crawling. Respect commercial-use restrictions, robots policies, rate limits, and source terms. Keep adapters configurable and easy to disable.

Do not auto-purchase, auto-publish, delete, invite, or send external messages. Generating a draft is different from publishing it.
