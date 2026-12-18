# LTI 1.3 Tool integration — Architecture

This document describes how the LTI 1.3 integration works end to end: why it
is built the way it is, and what happens on each request. It is complemented
by the [configuration reference](configuration.md), the LMS-registration and
usage guides, and the [known limitations](known-limitations.md).

---

## Overview

An LTI activity in an LMS launches a Docs document inside the LMS page. The
flow is:

1. **Login initiation** (`GET/POST /api/v1.0/lti/login/`): the LMS sends the browser to
   Docs with an OIDC login request. Docs validates the platform (from
   `iss`/`client_id` against its platform provider), stores a single-use
   `nonce` in the cache, and redirects the browser to the platform's
   authorization endpoint.
2. **Launch** (`POST /api/v1.0/lti/launch/`): the platform POSTs a signed `id_token`
   back to Docs. Docs verifies the signature against the platform's JWKS,
   checks the LTI claims (`iss`, `aud`/`azp`, `exp`/`iat`, single-use `nonce`,
   `deployment_id`, message type, version), then resolves the user and
   activity.
3. **Session**: on a successful resource-link launch, Docs creates a Django
   session carrying an `lti_context`, sets the session/CSRF cookies
   `SameSite=None; Secure; Partitioned`, and redirects to the entry page of
   Docs, `/embedded/enter/#code=…&next=/docs/<document_id>/`. The session is
   an embedded session of Docs, framed by the origins of the platform.
4. **In-frame display**: the entry page runs a cookie probe. If the
   partitioned cookie survives, it opens the regular document page,
   `/docs/<document_id>/`, which shows the document **embedded**: the full
   editor without the menus of Docs, since the request grants an access to
   that document. If the cookie is dropped (typically Safari), the page offers
   "Open in a new tab".

All the LTI endpoints live under the API prefix (`/api/v1.0/lti/`), which the
ingress already routes to the backend, like the OIDC login of Docs: an LTI
deployment needs no route of its own.

Every request that carries an LTI session gets an **effective role** computed
per request, never persisted on the `DocumentAccess` table.

---

## Why this shape

- **Docs is the Tool, no gateway.** A dedicated LTI gateway microservice was
  considered and dropped: it would be one more service for every institution to
  deploy, for no benefit with a single application. The `lti` Django app is
  self-contained, installed as a third-party application from its package,
  and written so it can later be ported to
  `django-lasuite` or moved to a repository of its own.
- **Platforms are configuration.** A platform is a frozen dataclass returned by
  a *provider*. The default provider reads `LTI_PLATFORMS` (a JSON list through
  the docker-secrets file pattern); `LTI_PLATFORM_PROVIDER` (a dotted path)
  selects the provider class so a future provider can read a secured
  configuration store (Vault, a secrets manager, …) without touching the LTI
  code. There is no `LtiPlatform` model and no admin screen.
- **One `LtiLink` row per LMS activity.** The row binds
  `(platform_key, deployment_id, resource_link_id)` to a Docs document and a
  mode. It is the server-side access control: an activity opens a document
  only through its row, and a Docs admin can deactivate any row. Activities
  point at the **original Docs URL** of the document (the launch
  `target_link_uri`), so an instructor can also paste a Docs URL in the LMS
  and have it open the same document.
- **Ghost users instead of real-user creation.** LTI users who do not match an
  existing Docs account get a deterministic, course-scoped ghost rather than a
  real user. Docs never creates real users through LTI.

---

## User identity

Docs resolves the user of a launch with `lti.services.identity.resolve_user`.

### Matching mode (`auto_match_user=true`)

The `match_claim` of the launch must match the `match_user_field` of **exactly
one active**, non-staff, non-superuser Docs user. No match, several matches, an
inactive, staff, or superuser match, or a missing claim all fall through to the
ghost. Ghosts, staff, and superuser accounts are never matched.

| Platform key | Values | Default |
| --- | --- | --- |
| `match_claim` | `email`, `lis.person_sourcedid` | `email` |
| `match_user_field` | `email` (ignoring case), `sub` (exactly) | `email` |

`lis.person_sourcedid` is the `person_sourcedid` of the
`https://purl.imsglobal.org/spec/lti/claim/lis` claim. It suits `sub` when the
identity provider of Docs uses that same identifier as the subject of its
users. Both lists are closed: matching opens a session as the user found, so it
only relies on values that identify one person.

Matching trusts the LMS: whoever controls the value the LMS sends opens Docs
as the user it designates. Only enable it for an LMS whose value comes from
the institution's directory and cannot be edited by its users.

#### Possible extension: a link confirmed by the Docs user

Not implemented. To stop trusting the LMS alone, the first launch that matches
an account could ask its owner to confirm the link instead of opening the
session at once:

1. The launch finds the Docs account by its matching claim (`match_claim`),
   as today, but opens nothing
   yet: it shows a screen asking the user to sign in to Docs once (the usual
   OIDC login, in a top-level window since the iframe cannot carry it).
2. If the signed-in user is the account the claim designated, Docs records
   the link: the platform key and the LMS `sub` of the launch, bound to that
   account. A different signed-in user, or a cancelled login, records nothing.
3. Later launches are matched through that record, the `sub` the LMS signs,
   and no longer through the matching claim: a changed or forged email or
   identifier cannot redirect them to another account. The account owner, or an administrator, can
   remove the link.

Until the link is confirmed, the launch can run as a ghost, so learners are
never blocked. This takes a model for the links, the confirmation screen and
its page in the account, and an administration view to list and remove them.

### Ghost users

A *ghost user* is a plain `core.User` row with a **deterministic, structured
`sub`**:

```
lti:<platform_key>:<context_key|->:<user_key>
```

- `platform_key` is an HMAC-SHA256 keyed digest (`LTI_GHOST_SUB_SECRET`) of the
  platform's configured key, truncated to 128 bits and formatted as a UUID.
- `context_key` is the same HMAC over the LMS context (course) id. It is the
  literal `-` when the launch carries no context or when
  `ghost_user_per_context=false` (one platform-level ghost per user).
- `user_key` is the same HMAC over the raw LMS `sub`.

Ghosts have an empty email and an unusable password: they can only act inside
an LTI session. Re-launching the same LMS user in the same course resolves to
the same ghost. Recreating a platform (with a new configured key) yields new
ghosts.

The `sub` format is stable and deterministic so ghosts can be cleaned up by
`sub` prefix (`lti:<platform_key>:`). The HMAC keying means the raw LMS ids
are never stored and cannot be guessed from the `sub`.

> **Never rotate `LTI_GHOST_SUB_SECRET`.** Changing it turns every existing
> ghost into a brand-new user (all their documents, accesses and comments are
> orphaned from them). It must stay stable for the lifetime of the platform
> registration.

#### Possible extension: rotating the ghost secret

Not implemented. The `sub`s cannot be recomputed in bulk with a new secret:
that would take the course id and LMS `sub` of every ghost, which Docs
deliberately does not store, and an HMAC cannot be reversed to recover them.
A rotation can still be done gradually, since every launch brings those values
back:

1. A new setting, `LTI_GHOST_SUB_SECRET_PREVIOUS`, lists the former secrets
   while `LTI_GHOST_SUB_SECRET` holds the new one.
2. A launch computes the ghost `sub` with the new secret. When no user has
   it, the launch computes it again with each former secret; a ghost found
   that way is renamed to the new `sub`, in the same transaction, and keeps
   its documents, accesses and comments. A ghost that already exists under
   the new `sub` wins, and the conflict is logged.
3. The clean-up of the ghosts of a platform or a course, which works by `sub`
   prefix, looks for the prefixes of every secret, the prefix depending on the
   secret too.
4. After a period chosen by the operator, an academic year for instance, the
   former secret is removed. The ghosts that never came back keep their old
   `sub`: they are inactive accounts, which the ghost clean-up can remove.

This takes the setting, the cascading lookup and renaming in
`lti.services.identity`, the prefix lookups, tests (rotation, removal of the
former secret, conflict) and a rotation procedure in the configuration guide.

Ghost users are **not** visible in user search, cannot be invited to documents
through the sharing dialog, and cannot log in through OIDC/SSO. Ghost
instructors can, however, select content through deep linking and activate
their own pending rows.

---

## Activity resolution

The `lti` app has one model, `LtiLink`, one row per LMS activity:

| Field | Purpose |
| --- | --- |
| `platform_key` | key of the LTI platform (from the provider) |
| `deployment_id` | deployment id of the platform registration |
| `resource_link_id` | LMS identifier of the activity; `null` while the row is *pending* |
| `document` | FK to `core.Document` (CASCADE) |
| `mode` | `collaborative` or `handout` |
| `source` | `deep_link` (created through the content picker) or `url` (activated from a pasted URL) |
| `created_by` | the user who selected (deep link) or activated (pasted URL) the activity |
| `is_active` | admin switch |
| `context_id`, `context_title`, `resource_link_title` | refreshed at each launch, for a later sharing-dialog display |
| `last_launch_at` | updated at each launch |

A row with a `null` `resource_link_id` is **pending**: it records the selection
(deep link) or a pasted-URL launch awaiting activation. Pending rows expire
after `LTI_PENDING_LINK_TTL_DAYS` (default 30) and are then ignored by launch
resolution; they can be deleted from the admin.

### The resolution algorithm

When Docs receives a resource-link launch, it resolves the activity from the
launch's `target_link_uri` (the `https://purl.imsglobal.org/spec/lti/claim/target_link_uri`
claim) — the **original Docs URL** (`/docs/<uuid>/` on Docs' own origin). Anything else in `target_link_uri` (foreign origin, unknown
path) is ignored.

The steps, in order:

1. **The launching instructor's own pending row is consumed.** If the launching
   user has an instructor-like LTI role *and* is the author of a valid pending
   row for the target document (on this platform/deployment), that row is
   consumed: it becomes the completed row (or re-points / updates an existing
   completed row for the activity) with its document **and mode**. This is
   also how a *new content selection* on an existing activity changes its mode
   and/or document — it applies at the selector's next launch.
2. **A completed row is used.** If a completed row exists for
   `(platform_key, deployment_id, resource_link_id)` and its document matches
   the target (or there is no usable target to compare against), that row and
   its mode are used.
3. **The activation screen.** If there is no usable row (or the activity now
   names another document) and the launching user is an instructor-like LTI
   role **and** is a matched (non-ghost) user who is `owner` or
   `administrator` of the target document, Docs redirects (303) to the
   frontend **activate** plugin page (`/apps/lti/activate/`), where the
   instructor chooses the mode (*Collaborative* / *Handout*, pre-selected
   from the current mode when re-pointing) and the token, title and mode
   travel in the URL fragment. Confirming POSTs the token and mode as JSON
   to `/api/v1.0/lti/activate/`, which consumes the single-use activation
   token (10-minute TTL) and creates or re-points the
   `LtiLink` row with `source=url`, answering `{"redirect": <url>}` — the
   document URL the launch finishes on — which the page then opens.
4. **"Waiting for your instructor"** — a 303 to `/apps/lti/waiting/` — for
   learners; an instructor who may not activate (not `owner`/`administrator`)
   is sent instead to the frontend **error** page
   (`/apps/lti/error/?reason=activation-refused`).
5. **"Activity not configured"** — a 303 to
   `/apps/lti/error/?reason=not-configured` — when there is no row and no
   usable target at all.

A `custom.docs_mode` or `custom.docs_ref` parameter sent by the LMS is ignored
— the mode lives only on the `LtiLink`.

Every other launch refusal 303-redirects to the frontend **error** page with a
user-facing `reason` kind: an **inactive** row (`LINK_INACTIVE`) or a
**deleted** document (`DOCUMENT_MISSING`) as `invalid`, a deactivated or
unknown platform as `platform`, a state/nonce failure as `expired`, the
remaining claim/signature failures as `invalid`. The internal reason code
never reaches the URL. Titles and `last_launch_at` are refreshed at each
launch.

### Course copy

A course copied in the LMS gives each copied activity a **new**
`resource_link_id`, so each copied activity is treated as a brand-new pending
activity: it needs an authorised instructor launch in the new course. Until
then learners in the copied course see "waiting for your instructor". Once
activated, the copied activity opens the **same document**. To start a fresh
copy for a new cohort, the instructor redoes the content selection in the
LMS and picks **Duplicate**.

---

## Session and roles

### The `lti_context` session

On a successful launch, Docs stores the following in the Django session:

```
request.session["lti_context"] = {
    "platform_key": <platform key>,
    "link_id": <LtiLink id>,
    "document_id": <Launched document id>,
    "lti_role": <first LTI role URI>,
    "expires_at": <ISO datetime, 12 hours from now>,
}
```

This is *not* persisted on any model — it lives for the duration of the Django
session (12 hours, refreshed on each launch). A request-scoped middleware
(`lti.middleware.LtiContextMiddleware`) reads it and attaches a lightweight
`LtiContext` object to `request.user` for that request only. The middleware
fails closed: it logs the session out if the platform is no longer configured,
the link no longer exists, the link is inactive or was re-pointed to another
document, the context is expired, the document is deleted, the authenticated
user is inactive, staff, or superuser, or the session carries both a
resource-link key and a non-`None` deep-link key. Keeping the user logged in without the context would lift
the confinement and open the rest of Docs to a session that was only entitled
to one document.

### Partitioned cookies

The launch marks the session as embedded in the platform
(`core.embedding.embed_session`): Docs then re-stamps its session and CSRF
cookies with `SameSite=None; Secure; Partitioned`. This lets the cookies work *inside the
LMS iframe* (the LMS is a different origin, so a plain third-party cookie
would be dropped). Because the cookie is **partitioned by site**, it lives in
a separate jar keyed by the top-level site (the LMS) and does not overwrite
or leak into the user's own first-party Docs session.

### The interface language

The embedded session renders Docs (the plugin pages and the document) in the
language the LMS declares for the learner, not the user's profile language.
At launch, Docs reads the `locale` of the
`https://purl.imsglobal.org/spec/lti/claim/launch_presentation` claim of the
verified `id_token` (a BCP 47 tag such as `fr-FR` or `de`) and maps it to a
`settings.LANGUAGES` code, which it stores in the embedded session as its
`language`. The mapping is a pure function
(`lti.services.locale.map_locale_to_language`):

- the locale is matched **case-insensitively** against each language code
  first, so `fr-FR` matches `fr-fr`;
- when it matches none, the locale's **primary subtag** (the text before
  `-`) is matched against the primary subtag of each language code, so `de`
  maps to `de-de`;
- when neither rule matches (an empty locale, or a tag such as `zh-CN` that
  is not a Docs interface language), no language is stored and Docs keeps
  its default/profile behaviour;
- a code is only ever returned when it is one of `settings.LANGUAGES`, so
  the embedded session never names a language Docs does not ship.

The mapped language is stored on the embedded session for **matched and
ghost users alike**, and the user's own `language` setting is **never
written** — the launch language is a per-session property, not a change to
any account. The deep-link picker and the new-tab fallback carry the same
mapped language: the picker embeds its own session with it, and the hand-off
code reconstructs the embedded session — `language` included — in the new
tab, so the document stays in the LMS language there too. When a pasted-URL
activity goes through the activation screen, the resolving launch stores the
mapped language on the session so the activation finish opens the document in
the same language (reading back and clearing it, since the activation step
has no `id_token` of its own).

> The Docs side must be able to render an embedded session in a given
> language for this to be observable: `embed_session` must accept a
> `language` and `/api/v1.0/users/me/` must return it for an embedded
> session. That capability ships with the plugin system of Docs
> ([workspacecommons/docs](https://github.com/workspacecommons/docs/tree/lti/v1));
> without it the session still launches, simply in the profile/default
> language.

### Role computation

On each request of an LTI session, `LtiContextMiddleware` validates the
launched link and grants the request an access: a role on the launched
document and its descendants, granted to the user of the request
(`request.user.grant_access()`, read back with `get_granted_access()`). Core honours it
like a stored access, without knowing where it comes from:

- in `Document.get_role()`, hence in every ability the API checks, as the
  highest of the stored roles and the granted one;
- in `readable_per_se`, as an SQL condition on the document path, which is
  what `media_auth` uses to serve the attachments of the document;
- in the document tree, which starts at the launched document and shows
  nothing above it, since the request is about that document;
- in `/api/v1.0/users/me/`, whose `granted_access` makes the frontend show the
  document embedded, without the menus of Docs (core's generic embedded
  mode).

The middleware already loads the link and its document to validate the
session, so granting the access costs no query.

- The `roles` claim of a launch is a **list** and the standard does not order
  it: a user may hold `[Learner, Instructor]` as well as `[Instructor,
  Learner]`. The whole list is read, and an instructor-like role wins whatever
  its position (otherwise the first role is kept). That single role is stored
  in the session (`lti_role`).
- Instructor-like roles are the course staff (`membership#Instructor`,
  `TeachingAssistant`, `ContentDeveloper`, `Mentor`) and the administrators
  (`membership#Administrator`, `institution/person#Administrator`,
  `system/person#Administrator`), plus sub-roles of an instructor or
  administrator principal role (`membership/Instructor#TeachingAssistant`) and
  the bare short names (`Instructor`) that LTI 1.3 still allows. They grant
  `EDITOR`, and are the users who may activate an activity (see above). The
  rule lives in one place, `lti.enums.is_instructor_role`.
- All other roles (learners and unknown values) grant `EDITOR` for a
  `collaborative` activity and `READER` for a `handout` activity.
- Roles are capped **below** `owner`/`administrator`: LTI never grants document
  ownership.
- The access only covers the launched document and its descendants (a tree
  `path` prefix), matching the confinement enforced by the DRF permission
  layer.

There is **no `DocumentAccess` row** for learners: the role exists only for the
duration of each request.

### Confinement (sharing refusal)

A DRF permission class (`lti.permissions.LtiPermission`) is declared on the
application's `LtiConfig` and collected at startup by Docs' `CoreConfig.ready()`
into the generic `API_EXTRA_PERMISSION_CLASSES` hook. For any request carrying
an `lti_context` session it refuses:

- sharing-management and ask-for-access endpoints
  (`DocumentAccessViewSet`, `InvitationViewset`,
  `DocumentAskForAccessViewSet`);
- user search (`UserViewSet.list`);
- document listing/creation/management actions (`DocumentViewSet.list`,
  `.create`, `.all`, `.search`, `.trashbin`, `.favorite_list`,
  `.link_configuration`);
- duplicating the launched document itself (or duplicating a sub-document
  without `children_create` on its parent, which would otherwise create a new
  root document outside the subtree);
- moving the launched document itself, or moving any sub-document to a
  destination outside the launched document's subtree (including as a sibling
  of the launched document).

It also confines document detail/sub-document endpoints to the launched
document's **subtree**: any target document whose path is outside
`lti_context.document_id`'s subtree gets a 403. The class is a no-op for
non-LTI sessions, so normal Docs behaviour is untouched.

A deep-linking launch opens a session with no `lti_context` (there is no
activity yet), which is confined even more: it may only reach its own profile
(`UserViewSet`, except the user search) and the deep-link API, served by views
of the `lti` app. Every other endpoint of the API gets a 403, also once the
deep-link settings have expired. Matching trusts the platform for the identity
of the user (see above): without this, a platform sending another user's email
or identifier in a deep-linking request would get that whole Docs account.

---

## The launch state binding

LTI 1.3 launches are cross-origin POSTs from the LMS to Docs, carrying no
Django CSRF token. The `state` binding is the login-CSRF protection.

- **IMS LTI client-side postMessages** (when the LMS sends `lti_storage_target`
  in the login request): the `state` is stored in the platform's storage
  window (`lti.put_data` at login, `lti.get_data` at launch) and compared
  client-side against the `state` the platform echoes. This is the preferred
  and strongest path — it survives third-party cookie blocking.
- **Server-side fallback** otherwise: the `state` and `nonce` are held in the
  Django cache (single-use, 5 minutes). The residual login-CSRF risk is
  documented in [known limitations](known-limitations.md).

The single-use `nonce` is *always* persisted server-side (deleted on first
use); a replayed `nonce` is refused (`NONCE_REUSED`).

Docs never trusts a caller-supplied `redirect_uri`: the id_token is always
posted back to Docs' own launch URL.

---

## The new-tab fallback

When the launch succeeds but the browser does not keep the partitioned
session cookie (the cookie probe fails — typically Safari), the entry page
offers "Open in a new tab". The launch response stores a **single-use hand-off
code** in the cache (2-minute TTL, `core.embedding.create_handoff`) bound to
the user and to the LTI context of the session, and passes it in the fragment
of the redirect URL (`/embedded/enter/#code=…`): the browser never sends a
fragment to a server, so the code stays out of server and proxy logs, and the
page removes it from the address once read, so it does not stay in the
history either. Opened top level in the new tab, the same page calls
`POST /api/v1.0/embedded/session/` with that code, which opens a first-party
session carrying the LTI context, then opens the document.

Because the code logs the browser in, another site must not be able to post
its own code to it (login CSRF): the endpoint only reads JSON, which a plain
HTML form cannot send, and refuses the requests the browser marks as coming
from another site (`Sec-Fetch-Site`). The activation endpoint
(`POST /api/v1.0/lti/activate/`) reads the same JSON-only body and applies
the same cross-site check.

The hand-off exchange opens a **first-party** session, so it replaces any
existing first-party Docs session of another user (documented in
[known limitations](known-limitations.md)).

---

## Deep linking

An LMS that supports LTI 1.3 Deep Linking lets an instructor add a Docs
activity from the LMS content picker. Docs handles an `LtiDeepLinkingRequest`
launch, stores the deep-linking settings (return URL, echoed `data`, token
fields) server-side in the session, and sends the instructor to the picker,
`/apps/lti/deep-link/`: the page of the frontend plugin of the application
(the `@workspacecommons/docs-plugin-lti` package, from the `docs-plugin-lti`
repository, built into the frontend with
[`DOCS_FRONTEND_PLUGINS=@workspacecommons/docs-plugin-lti`](https://github.com/workspacecommons/docs/blob/lti/v1/documentation/third-party-apps.md)).

In the picker, the instructor enters a title, chooses a mode
(*Collaborative* / *Handout*), and picks one of:

- **Create a new document** — a new root document owned by the matched
  instructor plus (when configured) the platform's service account. Ghost
  users can only use this action, and only when the platform has a service
  account (the ghost may not be a document owner).
- **Use an existing document** (matched users only) — choose one of the root
  documents where the user is `owner` or `administrator`.
- **Duplicate an existing document** (matched users only) — copy the document
  (descendants included, accesses not copied) using Docs' core duplication
  service.

In every case, a **pending `LtiLink` row** is created for the selected
document, mode, selecting user, and platform/deployment (`source=deep_link`),
and the signed `LtiDeepLinkingResponse` JWT (one `ltiResourceLink` item, URL =
the document's original `https://<docs>/docs/<id>/`, no custom parameter) is
auto-posted to the LMS return URL.

The activity is **pending** until the selecting instructor (or the owner/
administrator of the document) launches it for the first time — see the
[activity resolution](#activity-resolution) above.

---

## Observability

Every LTI login-initiation and launch outcome emits one structured log line
through `lti.services.logging.log_launch_outcome` with:

- `reason`: a stable code from `lti.enums.LaunchReason` (see the
  [troubleshooting guide](troubleshooting.md));
- `platform`: the platform key (empty when the platform could not be
  resolved);
- `link_id`: the resolved `LtiLink` id (empty when none was resolved).

The raw `id_token` or any PII beyond these identifiers is never logged. When
the opt-in Prometheus metrics facility is enabled
(`PROMETHEUS_METRICS_ENABLED`), a counter labelled by `platform` and `reason`
is also incremented (never a document or user id in a label).

---

## Porting to `django-lasuite`

The `lti` app is written so the logic can later be ported to
[`django-lasuite`](https://github.com/suitenumerique/django-lasuite) for reuse
by other La Suite applications. Two invariants make this possible:

- **One-way imports**: `lti` may import from `core`, but nothing under `core/`
  may import `lti`. `core` only reads the access a request grants
  (`request.user.get_granted_access()`) and collects at startup, through its
  `CoreConfig.ready()`, the contributions the application declares on its
  `LtiConfig`: the API permission class into the generic
  `API_EXTRA_PERMISSION_CLASSES` setting, the framing-origins provider into
  `EMBEDDING_FRAME_ANCESTORS_PROVIDERS`, and the `lti` feature into `FEATURES`
  (shown by `/api/v1.0/config/`, which the LTI pages of the frontend check).
  This is enforced in CI.
- **The platform provider and secret handling** already follow the
  `django-lasuite` conventions (docker-secrets pattern, `SecretFileValue`,
  `values.Value(...)` over bare `os.environ.get()`).

A future port would move the `lti` app (and its `Platform` provider interface)
to `django-lasuite` wholesale, leaving the `LtiLink` model and the
init/launch views as thin adapters that read the shared library.
