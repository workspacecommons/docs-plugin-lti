# LTI 1.3 Tool integration — Onboarding and troubleshooting

This guide covers bringing up Docs LTI for the first time, and diagnosing
failures once it is live.

---

## First-time onboarding checklist

1. **Install the application** — build the Docs images with its packages
   (see [Install it in Docs](../README.md#install-it-in-docs)).
   Confirm `/api/v1.0/config/` lists `lti` in its `FEATURES`.
2. **Mount the tool private key** — `LTI_TOOL_PRIVATE_KEY`, a key of its
   own for each environment.
3. **Set the ghost secret once** — `LTI_GHOST_SUB_SECRET`; never rotate it
   afterwards.
4. **Declare the LMS** in `LTI_PLATFORMS` (or point `LTI_PLATFORM_PROVIDER` at
   your provider). Only their origins may frame Docs; set
   `LTI_FRAME_ANCESTORS` if the LMS pages are on another origin.
5. **Check the JWKS** — `GET /api/v1.0/lti/jwks/` must return at least one
   key whose `kid` matches the tool key.
6. **Register Docs in the LMS** and add one activity
   ([lms-registration.md](lms-registration.md)).
7. **First smoke-test launch** — as a matched user with an instructor-like LTI
   role who is `owner`/`administrator` of the target document, launch the
   activity. You should reach either the document (deep-linked) or the
   activation screen (pasted URL). Confirm the browser shows the in-frame
   editor (or the "Open in a new tab" fallback on Safari).
8. **Learners after activation** — a second browser (or incognito, so the
   launch is not someone else's session) launching the same activity should
   open the document with the role from the mode, not "waiting for your
   instructor".

If a step fails, read on — every launch outcome is logged with a stable reason
code.

---

## Reading the logs

Every LTI login-initiation and launch outcome produces **one structured log
line** through `lti.services.logging.log_launch_outcome` with at least:

- `reason` — the stable code from `lti.enums.LaunchReason` (below);
- `platform` — the resolved platform key (empty when the platform could not
  be resolved);
- `link_id` — the resolved `LtiLink` id (empty when none).

The raw `id_token`, tokens, PII (email, names, LMS subject) and document URLs
are **never logged**. When the opt-in Prometheus metrics facility is on, a
`reason`- and `platform`-labelled counter is also incremented.

To see them while debugging:

```bash
# backend container
grep -E '"reason"|reason=' <logfile>
```

---

## Reason codes at a glance

### Login initiation

| Code | Meaning |
| --- | --- |
| `LOGIN_OK` | Initiation succeeded; browser sent to the platform auth URL. The `path` field records `postmessage` (IMS storage) or `server` (cache fallback) for the `state`. |
| `LOGIN_PLATFORM_NOT_FOUND` | The `iss`/`client_id` did not resolve to a configured platform. |

### Token signature & claims

| Code | Meaning |
| --- | --- |
| `PLATFORM_NOT_FOUND` | The `id_token` `iss`/`aud` matched no configured platform. |
| `PLATFORM_INACTIVE` | The platform resolved but is inactive/unavailable. |
| `BAD_SIGNATURE` | Signature verification against the platform JWKS failed. |
| `INVALID_CLAIMS` | A claim check failed (`iss`/`aud`/`azp`, `exp`/`iat`, version, or a required message-type claim). |
| `NONCE_REUSED` | The `nonce` was already consumed — a replay. |
| `NONCE_MISSING` | The `nonce` was never issued. |
| `UNKNOWN_DEPLOYMENT` | The `deployment_id` is not in the platform's allowed list. |
| `UNSUPPORTED_MESSAGE_TYPE` | The `message_type` is not supported (launch or deep-link only). |
| `STATE_MISMATCH` | The `state` posted back does not match any issued state — login-CSRF binding failed. |

### Activity resolution

| Code | Meaning |
| --- | --- |
| `LINK_NOT_FOUND` | No `LtiLink` matched the launch triplet. |
| `LINK_INACTIVE` | The matched `LtiLink` was deactivated by an admin. |
| `LINK_NOT_CONFIGURED` | No completed or pending row could be resolved for the activity, and no `target_link_uri` usable on the Docs side; activity not configured. |
| `LINK_PENDING_ACTIVATION` | The activity matched a pending row; it needs an instructor to open it once (learners see "waiting for your instructor"). |
| `LINK_ACTIVATION_REFUSED` | A learner attempted to activate a pending row. |
| `LINK_ACTIVATED` | A pending row was just activated by an instructor launch and the launch proceeds. |
| `DOCUMENT_MISSING` | The document named by the resolved row no longer exists or is deleted. |

### Deep linking

| Code | Meaning |
| --- | --- |
| `DEEP_LINK_SETTINGS_MISSING` | The `LtiDeepLinkingRequest` had no usable `deep_link_return_url`. |
| `DEEP_LINK_SESSION_MISSING` | A deep-link API call had no active deep-linking session behind it. |
| `DEEP_LINK_DOCUMENT_REFUSED` | The deep-link session referenced a document it may not use (owner/administrator list only, matched users only). |
| `DEEP_LINK_NO_SERVICE_ACCOUNT` | A ghost requested `create`/`duplicate` but the platform has no service account, so no owner could be set. |

### Successful outcomes

| Code | Meaning |
| --- | --- |
| `LAUNCH_OK` | A normal launch succeeded. |
| `HANDOFF_OK` | The new-tab hand-off code was exchanged for a first-party session. |
| `HANDOFF_REJECTED` | The hand-off code was missing, unknown, expired, single-use-already-consumed, or its bound user no longer exists. |

---

## Common failure scenarios

Every launch refusal now 303-redirects the browser to the frontend **error**
plugin page (`/apps/lti/error/?reason=…`) with a user-facing kind rather than
rendering a blank or template refusal; the log reason codes below identify
the underlying cause regardless of the kind shown.

### "Waiting for your instructor" forever

Everyone launching the activity sees the waiting page. The `LINK_PENDING_ACTIVATION`
(or `LINK_ACTIVATION_REFUSED` for learners) reason means the activity is still
pending. An authorised instructor must launch it:

- for a **pasted-URL** activity: a matched (non-ghost) user with an instructor
  LTI role who is `owner`/`administrator` of the document;
- for a **deep-linked** activity: the selecting user, or the owner/administrator.

If the instructor is a **ghost** (no account match) they cannot activate a
pasted-URL activity — only their own deep-link selection. Check whether the
intended instructor is being resolved as a ghost (see "User is a ghost" below).

### "User is a ghost" when the instructor should be matched

The claim of the launch did not match exactly one active Docs user. With
`match_claim` set to `lis.person_sourcedid`, check that the LMS sends it and
that its value is the one held by the `match_user_field` of the account. With
the default, `email`, check:

- the LMS actually sends the `email` claim in the `id_token`;
- it is the same address as the Docs account's (case does not matter);
- no other Docs account has the same address;
- the Docs user is **active** and is **neither staff nor superuser** (admin
  accounts are never matched to LTI launches);
- `auto_match_user` is `true` for the platform (it defaults to `false`: without it every LTI user is a ghost).

### "Activity not configured" (`LINK_NOT_CONFIGURED`)

No row and no usable Docs-side target. Check that the activity's
`target_link_uri` is either empty or a Docs document URL (`/docs/…` on the
Docs origin). A third-party or percent-encoded URL is ignored.

### The launch fails before reaching the activity

- `BAD_SIGNATURE`/`INVALID_CLAIMS`/`NONCE_*`/`STATE_MISMATCH` — check the
  platform's `jwks_url`, `issuer`, `client_id`/`deployment_ids` and that the
  LMS and Docs clocks are reasonably in sync (`exp`/`iat`).
- `LOGIN_PLATFORM_NOT_FOUND` / `PLATFORM_NOT_FOUND` — the `iss`/`client_id`
  in `LTI_PLATFORMS` does not match what the LMS sends. Moodle's issuer is
  the site base URL; Stud.IP's is the value the plugin reports.
- `UNKNOWN_DEPLOYMENT` — the course's deployment id is not in
  `deployment_ids`.

### The document opens in a new tab instead of the iframe

This is expected on Safari and browsers that drop third-party cookies, and is
the designed fallback. If it happens on Chrome/Edge/Firefox, check that
the `frame-ancestors` of the pages includes the LMS origin (the origins of
the platform of the session, see
[configuration](configuration.md#who-may-frame-docs)) and that the browser is
not configured to block third-party cookies. If the page does not show at all,
the browser refused to frame it: check its console.

### An open session keeps running after deactivation

Deactivation logs LTI sessions out at their **next request** — an idle tab
with no new request may look active momentarily. Re-opening or refreshing
reflects the deactivation.

---

## Next steps after a successful bring-up

- Review [known limitations](known-limitations.md) for accepted trade-offs
  (copied activities, no sharing-dialog list yet, session replacement on the
  new-tab fallback, ghost account-linking still to come).
- For a production rollout across LMSes, verify the deployment wants to move
  the platform configuration into a **secured configuration store** via a
  custom `LTI_PLATFORM_PROVIDER` — see [configuration](configuration.md).
- If you later change `LTI_PLATFORM_PROVIDER`, `LTI_TOOL_PRIVATE_KEY` or
  `LTI_GHOST_SUB_SECRET`, re-run the onboarding checklist: the last two
  especially must not change casually.
