"""
Fake LMS service for the LTI end-to-end tests.

A tiny, self-contained HTTP service that plays the *platform* side of the
LTI 1.3 handshake against the real Docs tool so a Playwright browser test
can drive the full flow (login initiation → launch → embedded document →
deep linking) across two origins, with partitioned cookies and (when
configured) the ``lti_storage_target`` postMessage path.

It deliberately reuses the **same signing implementation as the pytest
suite** (``lti.tests.fixtures``, which itself delegates to
``core.tests.utils.jwt_helper``): ``build_id_token`` here is literally the
fixtures' ``build_id_token``, so a signed ``id_token`` in an e2e run and one
in a unit test are byte-for-byte produced by the same code path.

The service runs standalone from the backend image (``PYTHONPATH=/app``), so
it can ``import lti.tests.fixtures``. It is wired into ``compose-e2e.yml`` as
its own container on its own origin (default ``http://localhost:8084``) with
an internal docker-network alias (``http://fake-lms:8084``) the Docs backend
uses to fetch the platform JWKS.

Current model: activities point at the **original Docs URL** (the ``url`` a
deep-link response returns, or a URL an instructor pasted). There is no
``docs_ref``/``docs_mode`` custom parameter — the mode lives on the
``LtiLink`` row the Docs backend records, so this fake LMS concerns itself
only with which Docs URL an activity launches, not with its mode.
"""

from lti.fake_lms.server import FakeLMS, build_id_token

__all__ = ["FakeLMS", "build_id_token"]
