# LTI known limitations

This file records decisions and known limitations of the LTI 1.3 integration
that are not (or cannot be) resolved by code alone. It is complemented by the
full LTI documentation: [architecture](architecture.md),
[configuration](configuration.md), [LMS registration](lms-registration.md),
[usage](usage.md) and [troubleshooting](troubleshooting.md).

## User-facing limitations

These are the accepted trade-offs a teacher, learner or administrator hits in
day-to-day use. They are deliberate (see the product brief's "out of scope"
notes); they are listed here so nobody has to rediscover them.

- **A copied activity shares the same document.** When a course is copied in
the LMS, the copied activity does **not** duplicate the document — it opens
the same one. To give a new cohort a fresh copy, redo the content selection
in the LMS and pick "Duplicate".
- **Every activity, copied ones included, starts pending.** Until an
authorised instructor (owner/administrator of the document, or the author of
a pending deep-link row for it) launches a given activity in its course,
learners see "waiting for your instructor". A copied activity therefore needs
its own instructor launch in the new course.
- **Only Docs administrators can deactivate an activity.** There is, as yet,
**no list of LMS activities in the sharing dialog**, and document owners
cannot revoke the LMS activities that point at their document from Docs. A
Docs administrator deactivates an `LtiLink` row in the Django admin.
- **The new-tab fallback replaces the browser's first-party Docs session.**
Opening "Open in a new tab" exchanges a single-use code for a *first-party*
LTI session, which replaces any existing first-party Docs session of a
different user logged into Docs in that browser.
- **Individual / group mode is not implemented.** Only whole-course
`collaborative` and `handout` modes exist; there is no per-student or per-
group document.
- **Ghost account linking is a future feature.** A ghost user who later
wants to be attached to a real Docs account (started from the LMS) cannot
yet do so.
- **A match is not confirmed by the Docs user.** Matching trusts the value
the LMS sends (email or `lis.person_sourcedid`): anyone able to make the LMS
send another user's value opens Docs as that user. A link confirmed once by
the Docs user, after which the LMS `sub` is what counts, would remove that
trust; it is described in
[architecture](architecture.md#possible-extension-a-link-confirmed-by-the-docs-user)
but not implemented.
- **The ghost secret cannot be rotated.** Changing `LTI_GHOST_SUB_SECRET`
detaches every ghost from what it created. A gradual rotation, renaming each
ghost at its next launch, is described in
[architecture](architecture.md#possible-extension-rotating-the-ghost-secret)
but not implemented.
- **The LMS `sub` is never matched.** The `sub` of a launch is the LMS's own
user id (Moodle and Stud.IP both send their internal id), not the subject of
the identity provider Docs logs in with, even when both share one. Matching it
against Docs accounts would never succeed, so it is not offered.
- **There is no "course ended" signal.** Docs does not receive an LMS
event when a course ends; access to the documents of a finished course is
decided by revoking the platform, deactivating the activities, or archiving/
deleting the documents.
- **Ghost users are cleaned by `sub` prefix.** Ghosts cannot normally log in
outside LTI, but an administrator can list and remove them in the Django
admin by filtering on the `lti:<platform_key>:` `sub` prefix.
- **Deep-linked documents owned via a service account.** Ghost instructors
can only create documents when the platform declares a `service_account_email`
(which becomes the document owner); otherwise deep-linking `create`/`duplicate`
is refused for ghosts. See [configuration](configuration.md).

## `state` binding for launches that work inside an iframe

The OIDC `state` binding that protects the login-to-launch flow (the
login-CSRF check) is stored one of two ways, chosen per login by the LMS:

- **IMS LTI Client Side postMessages** when the login request carries
  `lti_storage_target`. The `state` lives in the platform's storage window
  (`lti.put_data` at login, `lti.get_data` at launch) and is compared
  client-side against the `state` the platform echoes. This is the preferred
  path: it works inside the LMS iframe even with third-party cookies blocked
  (the platform is a different origin, so a plain cookie would be dropped).
- **Server-side fallback** otherwise: the `state` is held in the cache
  (single-use, 5 minutes) instead of a cookie.

### Residual risk of the server-side fallback (login CSRF)

On the fallback path Docs puts the high-entropy `state` into the redirect URL
it sends the LMS, which is the standard OIDC approach, and looks it up in a
server-side cache at launch. Unlike a `SameSite`-and-`HttpOnly` cookie, the
URL-carried `state` can be observed by anything that can read that URL and is
not bound to a specific browser/session. The *login-CSRF* protection is
therefore weaker than the (removed) cookie approach:

- an attacker who can observe a victim's in-flight `state` value could replay
  that same `state`, with a signed `id_token` of their own, within the
  5-minute window and thereby "claim" the pairing;
- the actual access-control security is not lost — the `id_token` is still
  signature-verified against the platform JWKS and its `nonce` is single-use
  — but the launch is no longer cryptographically bound to *this* Docs login
  the way a cookie binding was.

The residual risk above is accepted for platforms that do not send
`lti_storage_target`, and is documented here rather than silently papered
over.

### What the postMessage path adds, and what it does not

On the postMessage path the browser compares the `state` it stored through
`lti.put_data` with the `state` echoed by the platform before re-submitting
the launch. That comparison runs client-side, so it protects launches that go
through the Docs launch page, but a request forged directly against
`/api/v1.0/lti/launch/` does not run it. The server therefore enforces the same
guarantees as on the fallback path: the re-submitted launch must carry a
`state` that Docs issued at login for the postMessage path, consumed on first
use (5-minute lifetime), plus the signature-verified `id_token` and its
single-use `nonce`. The postMessage path is thus at least as strong as the
fallback, with an additional browser binding for legitimate flows; it is not
a full cryptographic binding of the launch to one browser.

The messages are only sent to, and only accepted from, the origin of the
platform's authorization endpoint (`auth_login_url`), as the IMS
specification requires: another page holding the frame cannot read the stored
`state` nor answer in the platform's place. A platform whose `auth_login_url`
has no http(s) origin uses the server-side fallback.

### Operational notes

- The `lti.get_data`/`lti.put_data` postMessage traffic is sent with `*` as
  the target origin (the IMS spec allows the Tool to scope it; the platform
  storage frame is trusted). The pages inject their data through Django's
  `json_script` filter (no HTML injection into the executable script).
- The two rendered pages (`lti/templates/lti/login_postmessage.html` and
  `…/launch_postmessage.html`) embed inline scripts; the project's default
  CSP (`script-src 'none'`) would block them, so the LTI framing/CSP
  allowances must permit inline scripts on these LTI
  responses for the postMessage binding to actually execute in a browser.
