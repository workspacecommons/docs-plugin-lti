# LTI 1.3 Tool integration

Docs can act as an **LTI 1.3 Tool**: an external LMS (Moodle, Stud.IP, Canvas,
or any LTI 1.3–capable platform) embeds a *Docs activity* inside a course.
Learners click the activity and land directly in the right document — no Docs
account to create, no second login — with the right permissions: everybody
edits a shared collaborative document, or learners read-only a handout that
only instructors edit. The document is shown **inside the LMS page** (in an
iframe) when the browser supports it, and in a **new tab** otherwise.

This is an **optional** third-party application, not installed by default
(see [Install it in Docs](../README.md#install-it-in-docs)). Without it, Docs is unchanged: no tables,
no routes, no imports.

---

## Quick links

| Document | What it covers |
| --- | --- |
| [Architecture](architecture.md) | How the feature works end to end: login, launch, identity, activities, roles, sessions |
| [Configuration](configuration.md) | `LTI_PLATFORMS`, `LTI_PLATFORM_PROVIDER`, tool keys, the ghost secret, framing |
| [Registering Docs in an LMS](lms-registration.md) | Moodle and Stud.IP registration, the URLs and SSO matching claims |
| [Adding and managing activities](usage.md) | Deep linking, pasted URLs, activation, modes, deactivation, embedding and browser support |
| [Troubleshooting](troubleshooting.md) | Onboarding checklist, diagnosing failures, structured reason codes |
| [Known limitations](known-limitations.md) | Accepted trade-offs and decisions that cannot be fixed in code alone |

---

## At a glance

- **Docs is the LTI 1.3 Tool**: it fully validates the OIDC login/launch
  handshake, signs deep-linking responses, and publishes its public JWKS so an
  LMS can verify what Docs signs.
- **LMS platforms are configuration, not data**: they come from the
  `LTI_PLATFORMS` setting (a JSON list read through the docker-secrets pattern).
  `LTI_PLATFORM_PROVIDER` selects the class that reads that configuration, so a
  later deployment can plug in a provider that reads a secured configuration
  store without changing any LTI code. There is **no platform model** and no
  admin screen for platforms.
- **One model, `LtiLink`** (one row per LMS activity) binds the activity
  (platform, deployment, resource link) to a Docs document and a mode
  (`collaborative` or `handout`). The mode lives **in Docs only**, never in an
  LMS custom parameter. A Docs administrator can deactivate any row; open
  sessions stop at their next request.
- **Users are matched, or scoped as ghosts.** Matching (`auto_match_user=true`)
  uses exactly one active Docs user, found by a claim of the launch (`email`
  or `lis.person_sourcedid`) compared with a field of the account (its email
  or its SSO `sub`), chosen per platform; otherwise the LMS
  user becomes a deterministic, course-scoped **ghost user** whose identity is
  derived from an HMAC of the platform key, course id and LMS subject. Docs
  never creates real users through LTI.
- **Per-request roles** are computed from the `LtiLink` mode and the LTI role —
  no persistent `DocumentAccess` row is written for learners. Instructors are
  editors; learners are editors in `collaborative` mode and readers in
  `handout` mode. Roles never reach `owner`/`administrator` through LTI.
- **Sessions use partitioned cookies** (`SameSite=None; Secure; Partitioned`)
  so the Docs session works inside the LMS iframe without overwriting the
  user's own Docs session. Browsers that do not keep partitioned cookies
  (Safari) get a "Open in a new tab" fallback.

---

## Contents

- [Architecture](architecture.md)
- [Configuration](configuration.md)
- [Registering Docs in an LMS](lms-registration.md)
- [Adding and managing activities](usage.md)
- [Troubleshooting](troubleshooting.md)
- [Known limitations](known-limitations.md)
