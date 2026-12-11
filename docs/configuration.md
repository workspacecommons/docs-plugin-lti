# LTI 1.3 Tool integration — Configuration

This is the reference for every setting that controls the LTI feature. See the
[architecture](architecture.md) for how the pieces fit together, and
[Registering Docs in an LMS](lms-registration.md) for the per-LMS steps.

---

## Installing the application

The `lti` application is a third-party application of Docs: a deployment that
does not install it sees **no change at all** (no tables, no routes, no
imports). Install it by building the Docs images with its packages (see
[Install it in Docs](../README.md#install-it-in-docs)). Docs then:

- adds `lti` to `INSTALLED_APPS` and runs its migrations;
- lets it configure itself (`lti/conf.py`): its `LTI_*` settings, its rate
  limits and the `LtiContextMiddleware` and partitioned-cookie middleware;
  its DRF permission class and framing-origins provider are declared on the
  application's `LtiConfig` and collected at startup into the generic
  `API_EXTRA_PERMISSION_CLASSES` / `EMBEDDING_FRAME_ANCESTORS_PROVIDERS`;
- mounts its routes under `/api/v1.0/lti/`;
- shows the `lti` feature in the `FEATURES` of the `/config` endpoint, which
  the LTI pages of the frontend check.

---

## Platforms

LMS platforms are **configuration, not data**. A platform is a frozen
dataclass returned by a *platform provider*. The default provider,
`lti.platforms.SettingsPlatformProvider`, reads the `LTI_PLATFORMS` setting.

### `LTI_PLATFORMS`

A JSON **list** of platform objects. Because it may contain the `client_id`
(which some LMS require to be random/private), it is read through the
docker-secrets pattern:

```bash
# Either a file path (docker secrets) …
LTI_PLATFORMS_FILE=/run/secrets/lti_platforms.json

# … or the JSON inline (supported for convenience/small setups).
LTI_PLATFORMS='[
  {
    "key": "moodle",
    "name": "My Moodle",
    "issuer": "https://lms.example.com",
    "client_id": "a-random-client-id",
    "deployment_ids": ["1"],
    "auth_login_url": "https://lms.example.com/mod/lti/auth.php",
    "auth_token_url": "https://lms.example.com/mod/lti/token.php",
    "jwks_url": "https://lms.example.com/mod/lti/certs.php",
    "auto_match_user": true,
    "match_claim": "email",
    "match_user_field": "email",
    "ghost_user_per_context": true,
    "service_account_email": ""
  }
]'
```

Each platform object supports the following fields:

| Field | Required | Meaning |
| --- | --- | --- |
| `key` | yes | Stable, unique identifier used as the platform's identity prefix in ghost `sub`s and in structured log lines. Changing it breaks ghost identity — prefer to keep it stable. |
| `name` | yes | Human-readable LMS name (used in logs/admin only). |
| `issuer` | yes | The `iss` claim in the `id_token` (Moodle: the site base URL). |
| `client_id` | yes | The OAuth client id Docs must accept in `aud`/`azp`. |
| `deployment_ids` | yes (list) | Deployment ids that are allowed for this platform. The launch `deployment_id` must be in this list. |
| `auth_login_url` | yes | The platform's OIDC login initiation URL (see lms-registration). |
| `auth_token_url` | yes | Unused by Docs directly (reserved; Docs never calls the token endpoint for the standard launch flow) but kept on the dataclass for the deep-linking redirect flow. |
| `jwks_url` | yes | URL the platform publishes its public signing keys on. |
| `auto_match_user` | no (default `false`) | When `true`, match the LMS user to an existing Docs user, on `match_claim` and `match_user_field` (see architecture → User identity). **When omitted or `false`, every LTI user is a ghost** (course-scoped identity), whatever the launch says, so set it to `true` to let instructors work under their own Docs account (needed to use or duplicate existing documents, and to activate a pasted Docs URL). |
| `match_claim` | no (default `email`) | With `auto_match_user`, the claim of the launch identifying the user: `email`, or `lis.person_sourcedid` (the identifier of the person in the institution's information system, which an LMS sends only when it has it). |
| `match_user_field` | no (default `email`) | With `auto_match_user`, the field of the Docs user compared with that claim: `email` (ignoring case), or `sub` (the identifier given by the identity provider of Docs, compared exactly). |
| `ghost_user_per_context` | no (default `true`) | Whether ghosts are scoped per course (true, one ghost per user per course) or per platform (false, one ghost per user across courses). |
| `service_account_email` | no (default `""`) | Email of a Docs service account that becomes an `owner` of documents **created or duplicated** through deep linking. Required for ghost instructors to create documents (a ghost cannot be a document owner on its own). |

`LTI_PLATFORMS` is validated at startup (on the first
`get_platform_provider()` call): a malformed list or an inconsistent entry
fails closed (`ImproperlyConfigured`).

### `LTI_PLATFORM_PROVIDER`

A dotted path to the class that reads platform configuration. Default:
`lti.platforms.SettingsPlatformProvider` (reads `LTI_PLATFORMS`).

```bash
LTI_PLATFORM_PROVIDER=myorg.platforms.VaultPlatformProvider
```

A provider subclass must implement three methods:

- `get_platform(issuer, client_id)` — resolve a platform from a launch's
  `iss`/`client_id`;
- `get_platform_by_key(key)` — resolve a platform by its `key`;
- `list_platforms()` — list every configured platform.

Switching to a different provider class is how a deployment can read platform
config from a **secured configuration store** (Vault, a secrets manager, an
internal API) without changing any LTI code.

---

## Tool keys and secrets

Three secrets are involved. All of them are read through
`django-configurations` `values.Value(...)`/`lasuite.configuration.values.SecretFileValue`,
so a deployment mounts them either as a docker-secrets file
(`<NAME>_FILE=/run/secrets/…`) or, for small setups, inline as `<NAME>`.

### `LTI_TOOL_PRIVATE_KEY` — the tool signing key

Docs signs the Deep Linking response and (for the JWKS) announces its own
public key with this RSA **private** key:

```bash
# Either a PEM file (preferred) …
LTI_TOOL_PRIVATE_KEY_FILE=/run/secrets/lti_tool_private_key.pem
# … or the PEM inline.
LTI_TOOL_PRIVATE_KEY="-----BEGIN PRIVATE KEY-----…-----END PRIVATE KEY-----"
```

Docs publishes the **public** half at `GET /api/v1.0/lti/jwks/` so an LMS can
verify what Docs signs. This key must be a stable, long-lived RSA key — do not
rotate it unless absolutely necessary, and never reuse it between
environments. Docs refuses to start when LTI is enabled and the key is missing
or is not an RSA private key.

No configuration ships a key. Locally, `make generate-secret-keys` (run by
`make bootstrap`) creates `data/jwt/lti-private.pem` with the JWT keys, and
[`env.d/development/common`](https://github.com/suitenumerique/docs/blob/main/documentation/env.md)
points `LTI_TOOL_PRIVATE_KEY_FILE` at it.

### `LTI_GHOST_SUB_SECRET` — the ghost identity key

The HMAC signing key that derives ghost users' `sub` values from the platform
key, course id and LMS subject. It is used every time a launch resolves to an
unmatched user:

```bash
LTI_GHOST_SUB_SECRET_FILE=/run/secrets/lti_ghost_sub_secret
# or
LTI_GHOST_SUB_SECRET="a-long-random-string"
```

It must be at least 40 ASCII characters long, or Docs refuses to start: the
ghost `sub`s it names are visible through the API, so a short key could be
guessed from them. `openssl rand -base64 48` gives a suitable value.

> **Never rotate this value.** Because ghost `sub`s are a deterministic HMAC
> of this key, rotating it turns every existing ghost into a brand-new user —
> orphaning all the documents, accesses and comments they owned. It must remain
> stable for the whole life of the platform registration. A gradual rotation
> is possible in principle but not implemented, see
> [architecture](architecture.md#possible-extension-rotating-the-ghost-secret).
> The example value of
> [`env.d/development/common`](https://github.com/suitenumerique/docs/blob/main/documentation/env.md)
> is for local runs only.

### Note on the LMS-side secrets

The LMS also needs a client secret (used by the LMS to sign its own
`id_token`s), but **Docs never sees it**: Docs only verifies the LMS's
signature against the platform's *public* JWKS, and never holds any LMS
secret. The LMS's client secret lives in the LMS itself.

---

## Rate limits

The LTI endpoints are rate limited like the rest of the API, with these
scopes of `DEFAULT_THROTTLE_RATES` (a refusal is a `429` with `Retry-After`):

| Setting | Default | Counted per | Endpoints |
| --- | --- | --- | --- |
| `LTI_LAUNCH_THROTTLE_RATE` | `600/minute` | client address | login, launch, activation |
| `LTI_DEEP_LINK_THROTTLE_RATE` | `60/minute` | user | deep-linking API |

A whole campus may reach Docs from one address: raise the launch rate if a
class opening an activity at once gets refused.

---

## Framing and browsers

### Who may frame Docs

A platform shows Docs pages in an iframe: the backend launch and deep-link
responses, the entry page, the deep-link picker and the document pages. They
send a CSP
`frame-ancestors` directive instead of `X-Frame-Options: DENY`:

- for an LTI session, only the platform that launched it may frame them, so no
  other site can show a page where the session is active, even in a browser
  that does not partition its cookies;
- without one, every configured platform may: the page holds no session then,
  but a platform must still be able to show the launch, or the "open in a new
  tab" fallback when the browser drops the session cookie.

The origins of a platform are those of its `issuer` and of its
`auth_login_url`, read on each response, so adding or removing a platform needs
no other change, nor a restart. Without any platform, nothing may frame them.

An LTI session is an embedded session of Docs: the frontend nginx asks the
backend which origins may frame a page loaded in a frame. It needs the
environment variable `FRAME_ANCESTORS_URL`, and does not start without it:

```bash
# On the frontend, with the address it reaches the backend at
FRAME_ANCESTORS_URL=http://backend:8000/api/v1.0/embedded/frame-ancestors/
```

The Helm chart and the docker compose files of a Docs checkout with the plugin
system set it. Set it yourself with any other deployment, including an older
Helm chart (`frontend.envVars.FRAME_ANCESTORS_URL`).

The backend must accept this request: it carries the public host name, which
`DJANGO_ALLOWED_HOSTS` must list, and the headers of the original request. In
production, the proxy in front of the frontend must send
`X-Forwarded-Proto: https`, or the backend redirects the request to HTTPS and
the framed page fails with a `500`.

Set `LTI_FRAME_ANCESTORS` only when the LMS pages are served from an origin
that is neither of those:

```bash
# Space-separated list of origins allowed to frame the pages, replacing the
# platforms' origins.
LTI_FRAME_ANCESTORS="https://lms.example.com https://*.example.net"
```

### Browser support

| Browser | Support |
| --- | --- |
| Chrome / Edge | ✓ (partitioned-cookie iframe, ≥ 114); new-tab fallback available |
| Firefox | ✓ (≥ 141, third-party cookies blocked by default) |
| Safari | ✗ unreliable in iframe (third-party cookies restricted) → new-tab fallback |

---

## Other settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `LTI_PENDING_LINK_TTL_DAYS` | `30` | How long a *pending* `LtiLink` row (deep-link selection or pasted-URL awaiting activation) stays valid before it is ignored by launch resolution. |

Two further timing values are **fixed constants** in the code (not env-configurable):

- the single-use **activation token** that carries the mode choice from the launch screen to the activation/confirmation action expires after **10 minutes**;
- the single-use **new-tab hand-off code** expires after **2 minutes**.

---

## The fake LMS and the interface language

The e2e and the development flow use a fake LMS (`lti.fake_lms`, run as a
standalone process by `make e2e`). It sends Docs the `launch_presentation.locale`
claim on a per-activity basis, so an e2e scenario drives the language the
way a real LMS would: the activity declares a `locale` (a BCP 47 tag such as
`de` or `fr-FR`) and the launch carries it as
`https://purl.imsglobal.org/spec/lti/claim/launch_presentation.locale`. The
locale is set and cleared per activity through the fake LMS's test-control
`/api/setup/` endpoint, so a future test can make its scenario launch in any
language by configuring the activity's `locale` before the launch. When an
activity has no `locale`, the claim is omitted and Docs keeps its
default/profile behaviour (see
[architecture](architecture.md#the-interface-language)).

---

## How to set these in practice

See the per-LMS registration guide for the exact platform objects and the
[onboarding checklist](troubleshooting.md) for ordering. The universal
sequence is:

1. Build the Docs images with the LTI application
   (see [Install it in Docs](../README.md#install-it-in-docs)).
2. Generate and mount the tool private key (`LTI_TOOL_PRIVATE_KEY`).
3. Generate (once) a stable ghost secret (`LTI_GHOST_SUB_SECRET`).
4. Declare each LMS in `LTI_PLATFORMS` (or point `LTI_PLATFORM_PROVIDER` at
   your secured store).
5. Check that the frontend has `FRAME_ANCESTORS_URL` (see
   [who may frame Docs](#who-may-frame-docs)). Set `LTI_FRAME_ANCESTORS` only
   if the LMS pages are on another origin than its `issuer` and
   `auth_login_url`.
6. Register Docs in the LMS (see lms-registration).
