# LTI 1.3 Tool integration — Registering Docs in an LMS

This guide walks through registering **Docs as an LTI 1.3 Tool** (an *external
tool*) in Moodle and Stud.IP. It assumes the Docs deployment has already
[enabled and configured LTI](configuration.md) (platform object, tool key,
ghost secret).

For an LMS generic to any LTI 1.3 platform:

| Docs URL | Purpose | The LMS calls it: |
| --- | --- | --- |
| `https://<docs>/api/v1.0/lti/login/` | **OIDC login initiation** (Tool OpenID Connect login URL) | when the user clicks an activity |
| `https://<docs>/api/v1.0/lti/launch/` | **Launches** (Tool Redirect URL / Deep Linking URL) | POST with the signed `id_token` |
| `https://<docs>/api/v1.0/lti/jwks/` | **Tool JWKS** | to fetch Docs' public key and verify the deep-linking response |

The OIDC **Client ID** you enter in the LMS is the `client_id` of the matching
entry in `LTI_PLATFORMS`; the LMS **issuer** and **deployment id** must match
`issuer` and one of `deployment_ids`. Docs publishes no other discovery
document — the three URLs above are all the LMS needs.

---

## Before you begin

Collect from the Docs side of each environment:

- Docs images built with the LTI application
  (see [Install it in Docs](../README.md#install-it-in-docs))
- the three URLs above, with the real Docs origin substituted for `https://<docs>`
- a **client id** you will reuse in both the Docs `LTI_PLATFORMS` entry and
  the LMS tool registration
- the SaaS/IDP **issuer** and **deployment id** of the course tenant (from the
  LMS)
- whether to **match users** (`auto_match_user=true`), and on what (see
  [configuration](configuration.md)): by default on the `email` claim of the
  `id_token`, or on `lis.person_sourcedid`, the identifier of the person in
  the institution's information system (`match_claim`), compared with the
  email or the `sub` of the Docs accounts (`match_user_field`). With `sub`,
  that identifier must be the subject the identity provider of Docs gives its
  users.

---

## Moodle

1. **Enable LTI 1.3 in the site.** In Moodle, the LTI external tool module and
   the "Dynamic registration" are optional; for a static (key-based) Tool you
   just need the LTI activity type. Verify in
   *Site administration → Plugins → Activity modules → External tool* that LTI
   1.3 is supported.

2. **Add the external tool.**
   *Site administration → Plugins → Activity modules → External tool →
   Manage tools → Add tool.*

   | Field | Value |
   | --- | --- |
   | Tool name | e.g. `La Suite Docs` |
   | Tool URL | `https://<docs>/api/v1.0/lti/launch/` |
   | LTI version | LTI 1.3 |
   | Public key type | Keyset URL |
   | **Public keyset** | `https://<docs>/api/v1.0/lti/jwks/` |
   | **Initiate login URL** | `https://<docs>/api/v1.0/lti/login/` |
   | Redirection URI(s) | `https://<docs>/api/v1.0/lti/launch/` |
   | Default launch container | "New window" leaves the iframe decision to Docs; choose "Embed (iframe)" for in-page embedding |

   Moodle will generate a **Client ID** and a **Tool secret** and show the
   deployment id ("Tool configuration" → *Deployment id*). Record them.

   > Moodle **automatically adds its own public JWKS and its login/launch
   > URLs** when you enter the keyset URL — the `issuer` for Moodle is the
   > site base URL (e.g. `https://lms.example.com`), the login URL
   > `https://lms.example.com/mod/lti/auth.php`, the launch URL
   > `https://lms.example.com/mod/lti/launch.php` and the JWKS
   > `https://lms.example.com/mod/lti/certs.php`. These are the values Docs'
   > platform object needs.

3. **Add the Docs platform object.** Fill the corresponding entry in
   `LTI_PLATFORMS` (see [configuration](configuration.md)) with the issuer /
   client id / deployment id / login / launch / JWKS URLs Moodle just gave
   you.

4. **(Optional) Match users.** To match them by email, the default, note
   that Moodle only sends the `email` claim
   when the tool shares it: in the tool configuration, under *Privacy*, set
   **Share launcher's email with tool** to *Always*. With *Delegate* it
   depends on each activity, whose default is *Never*. Without the email,
   every user opens Docs as a ghost.

   To match them on the institution's identifier instead, set `match_claim`
   to `lis.person_sourcedid`: Moodle sends the **ID number** of the user
   profile in it, at every launch, whatever the privacy settings of the tool.
   A user whose ID number is empty opens Docs as a ghost. Only rely on it
   when the ID number comes from the institution's directory and users cannot
   change it.

5. **Add a Docs activity to a course.** *Turn editing on → Add an activity or
   resource → Docs* (the tool you registered), then **Select content**: the
   deep-linking page of Docs creates a document or picks an existing one.
   Moodle 4.5 no longer lets a teacher type a tool URL in an activity, so
   this is the only way to add one. A Docs URL reaches an activity through a
   course copy or a restored backup instead, whose first launch by an
   authorised instructor shows the
   **[activate plugin page](usage.md#activating-a-pasted-url-activity)**.

6. **(Optional) Let the frame take the height of the document.** Moodle
   gives the activity frame the height of the window, so a long document
   scrolls inside the frame while the Moodle page scrolls too. Docs asks for
   the height of its content with the `lti.frameResize` message, which
   Moodle 4.5 does not handle. A site administrator can add this snippet to
   *Site administration → Appearance → Additional HTML → Before BODY is
   closed*:

   ```html
   <script>
   (function () {
     var requested = null;
     function frame() { return document.getElementById('contentframe'); }
     function apply() {
       var f = frame();
       if (!f || !requested) { return; }
       f.style.height = requested + (f.offsetHeight - f.clientHeight) + 'px';
     }
     window.addEventListener('message', function (event) {
       var data = event.data;
       if (!frame() || event.source !== frame().contentWindow) { return; }
       if (!data || data.subject !== 'lti.frameResize') { return; }
       var height = parseInt(data.height, 10);
       if (height > 0) { requested = height; apply(); }
     });
     window.addEventListener('resize', function () { setTimeout(apply, 0); });
   })();
   </script>
   ```

   It only accepts the message from the activity frame. Platforms that
   support the message, such as Canvas, need nothing.

> Moodle's **course copy** gives the copied activities new `resource_link_id`s,
> so each copied activity becomes pending again until an authorised instructor
> launches it in the new course (it then opens the same document). See
> [Course copy](architecture.md#course-copy).

---

## Stud.IP

1. **Enable LTI 1.3 in the Stud.IP instance** (plugin must support LTI 1.3;
   the Stud.IP LTI plugin exposes the platform's OIDC login/JWKS URLs once an
   external tool is created).

2. **Create the external tool (LTI 1.3 consumer).** In the Stud.IP admin
   "LTI tools", create a new tool with:

   | Field | Value |
   | --- | --- |
   | Tool name | e.g. `La Suite Docs` |
   | Launch URL / Tool URL | `https://<docs>/api/v1.0/lti/launch/` |
   | LTI version | 1.3 |
   | **Tool public key** | Keyset URL → `https://<docs>/api/v1.0/lti/jwks/` |
   | **Login initiation URL** | `https://<docs>/api/v1.0/lti/login/` |
   | Redirection URI(s) | `https://<docs>/api/v1.0/lti/launch/` |

   Stud.IP returns a **Client ID** and its own issuer / JWKS / login/launch
   URLs. Record the client id and the deployment id Stud.IP associates with
   the course.

3. **Add the Docs platform object.** Fill the matching `LTI_PLATFORMS` entry
   with Stud.IP's issuer, client id, deployment id and its login/launch/JWKS
   URLs (these are the values Docs must trust at launch).

4. **(Optional) Match users.** Stud.IP always sends the `email` claim:
   matching by email needs nothing more. Before choosing
   `lis.person_sourcedid`, check with a real launch that your instance sends
   it.

5. **Add a Docs activity to a course** in the Stud.IP course content:
   - use the content picker to select/create a document, or
   - paste a Docs document URL as the tool launch resource, and
   - ensure the embedding container stays **in-frame** where possible.

Stud.IP's **course copy** follows the same rule as Moodle: copied activities
need an authorised instructor launch in the new course before learners see the
document (see [Course copy](architecture.md#course-copy)).

---

## Registration checklist

- [ ] Docs runs images built with the LTI application, with the tool key / ghost secret mounted
- [ ] The three Doc URLs (login, launch, JWKS) are reachable and the JWKS
      returns at least the tool's public key
- [ ] A platform object in `LTI_PLATFORMS` (or the provider) matches the LMS's
      issuer/client id/deployment id/login/launch/JWKS
- [ ] With `auto_match_user`, the claim named by `match_claim` is present in
      the LMS's `id_token` (`email`, the default: on Moodle, *Share launcher's
      email with tool* set to *Always*; `lis.person_sourcedid`: on Moodle, the
      ID number of the users is filled) and holds the value of the
      `match_user_field` of their Docs accounts (test with a real launch;
      check the reason code in logs if not)
- [ ] The LMS pages are on the origin of its `issuer` or `auth_login_url`, or
      `LTI_FRAME_ANCESTORS` lists them (see
      [who may frame Docs](configuration.md#who-may-frame-docs))
- [ ] One authorised instructor (owner/administrator of the target document)
      has launched the first activity so learners are not stuck on "waiting
      for your instructor"
