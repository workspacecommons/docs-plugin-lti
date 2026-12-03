# LTI 1.3 Tool integration — Adding and managing activities

This guide covers what instructors and learners see, once Docs is
[configured](configuration.md) and [registered](lms-registration.md) in the
LMS. There are two ways to add a Docs activity to a course, plus the
activation rule, how to change a mode, how to deactivate an activity, and how
the document is embedded in the browser.

---

## Adding an activity

### 1. Deep linking (the content picker)

Moodle and Stud.IP expose Docs as an LTI content tool. From the LMS content
picker, the instructor lands on Docs' `/apps/lti/deep-link/` screen inside the
picker, where they:

1. enter a **title** for the activity;
2. choose the **mode**:
   - **Collaborative** — everybody (instructors and learners) edits the
     document;
   - **Handout** — only instructors edit; learners read.
3. choose the **document**:
   - **Create a new document** (always available to matched instructors; for
     ghost instructors, only when the platform has a service account);
   - **Use an existing document** or **Duplicate an existing document**
     (matched instructors only — the root documents where they are `owner` or
     `administrator`).

Docs records a **pending** `LtiLink` row (document, mode, selecting user),
signs the Deep Linking response, and returns the activity URL to the LMS. The
activity's URL is the **original Docs URL** (`https://<docs>/docs/<id>/`).

### 2. Pasting a Docs URL

The instructor can also create a plain LTI activity and paste the Docs URL of
a document into it. The pasted URL becomes the activity's `target_link_uri`.
The activity is **pending** until the activation rule (below) completes it.

---

## The pending page and the activation rule

An activity is **pending** until an authorised instructor launches it.
Learners (or a non-owner instructor) who launch a pending activity are sent
to the friendly **"Waiting for your instructor"** plugin page
(`/apps/lti/waiting/`). An instructor who is **not**
owner/administrator of the document is sent to the **error** plugin page
(`/apps/lti/error/?reason=activation-refused`) with an explanation of the
rights needed.

A launch **activates** (completes) the activity only when:

- **Deep-linked activity:** the selecting instructor (or the owner/
  administrator of the document, or the author of the pending row) launches it
  — the pending row is consumed and its document + mode take effect.
- **Pasted-URL activity:** the launching user has an instructor-like LTI role
  **and** is a matched (non-ghost) user who is **owner or administrator** of
  the target document in Docs. Docs then sends the instructor to the **activate**
  plugin page (`/apps/lti/activate/`) inside the LMS iframe, where they choose
  the mode and confirm; the row is created with `source=url` and the launch
  continues into the document.

Once activated, anyone (learners included) launching the activity opens the
document with the role derived from the mode (see [roles](architecture.md#role-computation)).

> A **pending** deep-linked row expires after `LTI_PENDING_LINK_TTL_DAYS`
> (default 30) and is then ignored; it can be deleted from the admin. A copied
> activity is always pending until an authorised instructor launches it in the
> new course (see [Course copy](architecture.md#course-copy)).

---

### Activating a pasted URL activity

This is a summary of the activation rule from the previous section, stated on its own so it can be referenced directly:

> A pasted-URL activity is completed **only** by the first launch of a matched
> (non-ghost) user with an instructor-like LTI role who is `owner` or
> `administrator` of the target document. The instructor picks the mode on the
> activate plugin page (`/apps/lti/activate/`); confirming stores the row
> (`source=url`) and the launch continues. Learners first, or before an owner
> instructor activates, are sent to the "waiting for your instructor" page.

---

## Changing the mode

The mode lives on the `LtiLink` in **Docs**, never in an LMS custom parameter,
so it can only be changed by someone entitled on the document. Two ways:

1. **Redo the content selection (recommended).** The instructor edits the LMS
   activity through deep linking and selects the document again, choosing a
   different mode (or a different document, or *Duplicate*). The new pending
   row is consumed at that instructor's **next launch** of the activity, so the
   change takes effect once they (re)open it — learners see the old mode until
   then.
2. **In the Docs admin.** A Docs `administrator` (Django admin) edits the
   `LtiLink` row and changes its `mode`. This takes effect at the next request;
   current sessions keep the role until their context is re-resolved.

---

## Deactivating an activity

A Docs **administrator** can deactivate an activity in the Django admin by
unchecking `LtiLink.is_active`. Deactivating:

- refuses any subsequent launch of that activity (`LINK_INACTIVE`, log reason
  code) — learners and instructors alike see a refusal;
- logs already-open LTI sessions out at their **next request**, so the effect
  is near-immediate;
- leaves the rows in place, so an administrator can re-activate it later.

To fully revoke, an administrator can also:

- **archive or delete the document** (refuses launches with
  `DOCUMENT_MISSING`), and/or
- **remove the platform** from the platform provider, which stops *every*
  launch from that LMS.

> Learners never get a `DocumentAccess` row and cannot invite or share — a
> deactivated row is an effective lock for them. There is **no list of LMS
> activities in the sharing dialog yet**: only Docs administrators can manage
> activities (in the admin). Owners of a document cannot yet deactivate the
> LMS activities that point at it — that is a planned later feature (see
> [known limitations](known-limitations.md)).

---

## Embedding and browser support

The interface language is the LMS launch's, not the profile's: Docs reads
the `launch_presentation.locale` claim of the `id_token` and renders the
embedded plugin pages and document in the mapped Docs language (see
[architecture](architecture.md#the-interface-language)). An absent or unmapped
locale (one that is not a Docs interface language) keeps the user's
profile/default language. The user's own language setting is never changed by
a launch.

At launch Docs opens a partitioned-cookie LTI session and sends the user to
an entry page, which runs a **cookie probe**. If the browser keeps the
partitioned session cookie, it opens the regular document page,
`/docs/<document_id>/`, inside the LMS iframe. The session grants an access to
the activity document, so the page shows it **embedded**: full editor +
collaboration + comments/versions/export **per abilities**, sub-document tree
starting at the activity document, and no main menu, share button, user menu,
or instructor bar (the mode is changed via a new content selection, not
in-page). If not (typically
Safari, or a configured browser blocking third-party cookies), the page offers
**"Open in a new tab"**, which carries a single-use hand-off code
(`/embedded/enter/#code=…` → `POST /api/v1.0/embedded/session/`) and opens a
first-party LTI session in the new tab.

| Browser | In iframe | New tab |
| --- | --- | --- |
| Chrome / Edge (≥ 114) | ✓ | fallback |
| Firefox (≥ 141) | ✓ | fallback |
| Safari | ✗ unreliable | ✓ **default path** |

Inside a frame, the document page grows with its content and posts its
height to the platform (`lti.frameResize`), so that a platform supporting it
sizes the frame to the document and only its own page scrolls. A platform
that ignores the message keeps its frame height and the document scrolls in
it; for Moodle, see [registration](lms-registration.md).

The pages a platform frames send a `frame-ancestors` directive naming the
origins of the platform of the session, or of every platform without one (see
[configuration](configuration.md#who-may-frame-docs)), instead of
`X-Frame-Options: DENY`.

> **Fallback replaces a first-party session.** Opening the new-tab hand-off
> opens a *first-party* LTI session, so it replaces any existing first-party
> Docs session of a different user who is logged into Docs in that browser.
> This is an accepted limitation — see [known limitations](known-limitations.md).

---

## For a fresh course cohort

A **course copy** in the LMS does not duplicate the document. Each copied
activity is pending until an authorised instructor (owner/administrator of the
document, or author of a pending deep-link row for it) launches it in the new
course; it then opens the **same** document. To start from a blank copy for a
new cohort, redo the content selection in the LMS and pick **Duplicate**.
