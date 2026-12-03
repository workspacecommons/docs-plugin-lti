"""
Tests for structured LTI launch-outcome logging and counters.

Covers ``lti.services.logging``:

- ``log_launch_outcome`` emits exactly one structured log line carrying the
  reason code, platform key and link id as fields — never a token or PII —
  at the requested log level;
- ``record_launch_metric`` is a no-op when ``PROMETHEUS_METRICS_ENABLED`` is
  off (the default), matching ``core.instrumentation``'s contract;
- when metrics are enabled, ``record_launch_metric`` increments
  ``lti.metrics.LTI_LAUNCH_OUTCOMES`` with ``platform`` and ``reason``
  labels;
- the launch views route their outcomes through ``log_launch_outcome``, so a
  happy-path launch yields a ``LAUNCH_OK`` line with the platform key and
  link id, and a refusal yields a WARNING-level line.

The metric increment tests use the default prometheus registry (the counter
is defined in ``lti.metrics`` at import time). Because the counters are
process-global and shared with sibling tests, the tests record the value
*before* the call and assert a delta (same pattern as
``core/tests/test_prometheus_metrics.py``).
"""

import logging
from unittest import mock

from django.core.cache import cache
from django.test import RequestFactory
from django.urls import reverse

import pytest
import responses
from prometheus_client import REGISTRY

from core import factories as core_factories
from core.tests.utils.jwt_helper import build_jwks

from lti.enums import LaunchReason
from lti.factories import LtiLinkFactory
from lti.platforms import get_platform_provider
from lti.services import activity as activity_service
from lti.services.launch import (
    NONCE_CACHE_PREFIX,
    NONCE_CACHE_TTL,
    STATE_CACHE_PREFIX,
    STATE_CACHE_TTL,
)
from lti.services.logging import log_launch_outcome, record_launch_metric
from lti.tests import fixtures as lti_fixtures

pytestmark = pytest.mark.django_db

_METRIC = "docs_lti_launch_outcomes_total"


def _metric_value(labels):
    """Return the current value of the LTI outcome counter for the labels."""
    return REGISTRY.get_sample_value(_METRIC, labels) or 0


def _prime_launch(*, nonce, state):
    """Prepare a valid launch: stored nonce + server-side state."""
    cache.set(f"{NONCE_CACHE_PREFIX}{nonce}", nonce, NONCE_CACHE_TTL)
    cache.set(f"{STATE_CACHE_PREFIX}{state}", state, STATE_CACHE_TTL)


@pytest.fixture(autouse=True)
def _clear_cache():
    """Keep nonce/state cache isolated between tests (single-use semantics)."""
    cache.clear()
    yield
    cache.clear()


def _mock_platform_jwks(platform):
    """Serve the platform's JWKS endpoint for its unique ``jwks_url``."""
    jwks = responses.RequestsMock(assert_all_requests_are_fired=False)
    jwks.add(responses.GET, platform.jwks_url, json=build_jwks(lti_fixtures.PUBLIC_KEY))
    return jwks


def test_record_launch_metric_is_a_noop_when_metrics_are_off(settings):
    """
    With PROMETHEUS_METRICS_ENABLED=False the counter is not touched.

    ``lti.metrics.LTI_LAUNCH_OUTCOMES`` is patched so this test does not rely
    on the multiprocess-mode setup the real ``/metrics`` endpoint needs; the
    point is that ``record_launch_metric`` short-circuits before touching the
    counter when the flag is off.
    """
    settings.PROMETHEUS_METRICS_ENABLED = False
    with mock.patch("lti.metrics.LTI_LAUNCH_OUTCOMES") as mock_counter:
        record_launch_metric(LaunchReason.LAUNCH_OK, "platform-1")
    mock_counter.labels.assert_not_called()


def test_record_launch_metric_increments_the_counter_when_metrics_enabled(
    settings,
):
    """With metrics on, the counter labelled by platform+reason is incremented."""
    settings.PROMETHEUS_METRICS_ENABLED = True
    labels = {"platform": "platform-1", "reason": str(LaunchReason.LAUNCH_OK)}
    before = _metric_value(labels)

    record_launch_metric(LaunchReason.LAUNCH_OK, "platform-1")

    assert _metric_value(labels) == before + 1


def test_record_launch_metric_uses_distinct_labels_per_platform_and_reason(
    settings,
):
    """
    Different platform keys and reason codes produce separate counter
    samples (this is the no-identifier-in-labels guarantee).
    """
    settings.PROMETHEUS_METRICS_ENABLED = True
    ok_labels = {"platform": "p-a", "reason": str(LaunchReason.LAUNCH_OK)}
    refused_labels = {
        "platform": "p-b",
        "reason": str(LaunchReason.LINK_NOT_CONFIGURED),
    }
    before_ok = _metric_value(ok_labels)
    before_refused = _metric_value(refused_labels)

    record_launch_metric(LaunchReason.LAUNCH_OK, "p-a")
    record_launch_metric(LaunchReason.LINK_NOT_CONFIGURED, "p-b")
    record_launch_metric(LaunchReason.LAUNCH_OK, "p-a")

    assert _metric_value(ok_labels) == before_ok + 2
    assert _metric_value(refused_labels) == before_refused + 1


def test_log_launch_outcome_emits_one_structured_line(caplog):
    """A single INFO log line carries reason, platform and link_id fields."""
    with caplog.at_level(logging.INFO, logger="lti.services.logging"):
        log_launch_outcome(
            LaunchReason.LAUNCH_OK,
            platform_key="platform-1",
            link_id="link-1",
        )

    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 1
    assert "reason=LAUNCH_OK" in messages[0]
    assert "platform=platform-1" in messages[0]
    assert "link_id=link-1" in messages[0]


def test_log_launch_outcome_omits_fields_when_not_resolved(caplog):
    """An outcome before the platform/link is resolved logs empty fields."""
    with caplog.at_level(logging.INFO, logger="lti.services.logging"):
        log_launch_outcome(LaunchReason.STATE_MISMATCH)
    message = caplog.records[0].getMessage()
    assert message.endswith("reason=STATE_MISMATCH platform= link_id=")
    assert "link_id=None" not in message


def test_log_launch_outcome_forwards_to_record_launch_metric(settings):
    """
    ``log_launch_outcome`` passes the reason and platform to
    ``record_launch_metric`` so the two stay in lockstep.
    """
    settings.PROMETHEUS_METRICS_ENABLED = False
    with mock.patch("lti.services.logging.record_launch_metric") as mock_record:
        log_launch_outcome(
            LaunchReason.LAUNCH_OK, platform_key="platform-1", link_id="link-1"
        )
    mock_record.assert_called_once_with(LaunchReason.LAUNCH_OK, "platform-1")


def test_happy_launch_logs_launch_ok_with_platform_and_link(client, make_platform):
    """
    A happy-path resource-link launch logs LAUNCH_OK with the platform key
    and link id through the new structured path (not a view-local log).
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    jwks = _mock_platform_jwks(platform)

    document = core_factories.DocumentFactory()
    user = core_factories.UserFactory()
    LtiLinkFactory(
        platform_key=platform.key,
        deployment_id="deployment-1",
        resource_link_id="resource-link-1",
        document=document,
        mode="collaborative",
    )
    _prime_launch(nonce="a-valid-nonce", state="a-valid-state")
    token = lti_fixtures.build_id_token(
        issuer=platform.issuer,
        audience=platform.client_id,
        nonce="a-valid-nonce",
        deployment_id="deployment-1",
    )

    with (
        jwks,
        mock.patch("lti.services.identity.resolve_user", return_value=user),
        mock.patch("lti.views.log_launch_outcome") as mock_log,
    ):
        response = client.post(
            reverse("lti:launch"), {"state": "a-valid-state", "id_token": token}
        )

    assert response.status_code == 302
    # LAUNCH_OK is recorded with the platform key and the link id.
    mock_log.assert_called_once()
    call = mock_log.call_args
    assert call.args[0] == LaunchReason.LAUNCH_OK
    assert call.kwargs["platform_key"] == platform.key
    assert call.kwargs["link_id"]  # a real link id


def test_refused_launch_logs_warning_level(client, make_platform):
    """
    A launch that resolves to "not configured" logs a WARNING-level
    outcome (LINK_NOT_CONFIGURED) through the structured path.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    jwks = _mock_platform_jwks(platform)

    # No LtiLink row and no target_link_uri: the launch ends at the
    # "not configured" page.
    _prime_launch(nonce="a-valid-nonce", state="a-valid-state")
    token = lti_fixtures.build_id_token(
        issuer=platform.issuer,
        audience=platform.client_id,
        nonce="a-valid-nonce",
        deployment_id="deployment-1",
    )

    with (
        jwks,
        mock.patch(
            "lti.services.identity.resolve_user",
            return_value=core_factories.UserFactory(),
        ),
        mock.patch("lti.views.log_launch_outcome") as mock_log,
    ):
        response = client.post(
            reverse("lti:launch"), {"state": "a-valid-state", "id_token": token}
        )

    assert response.status_code == 303
    assert response.url == "/apps/lti/error/?reason=not-configured"
    mock_log.assert_called_once()
    call = mock_log.call_args
    assert call.args[0] == LaunchReason.LINK_NOT_CONFIGURED
    assert call.kwargs["platform_key"] == platform.key
    assert call.kwargs.get("level") == logging.WARNING


@pytest.mark.parametrize(
    "storage_target, path",
    [(None, "server"), ("post_message_forwarding", "postmessage")],
)
def test_login_logs_the_platform_and_the_path_taken(
    caplog, client, make_platform, storage_target, path
):
    """An operator can tell which platform logs in, and through which path."""
    platform = make_platform()
    data = {
        "iss": platform.issuer,
        "client_id": platform.client_id,
        "login_hint": "hint",
    }
    if storage_target:
        data["lti_storage_target"] = storage_target

    with caplog.at_level(logging.INFO, logger="lti.views"):
        client.post(reverse("lti:login"), data)

    assert f"reason=LOGIN_OK path={path} platform_id={platform.key}" in caplog.text


def test_login_of_an_unknown_platform_is_logged(caplog, client):
    """A login from an unknown platform is refused with a reason in the logs."""
    with caplog.at_level(logging.WARNING, logger="lti.views"):
        response = client.post(
            reverse("lti:login"), {"iss": "https://nobody.example", "client_id": "x"}
        )

    assert response.status_code == 400
    assert "reason=LOGIN_PLATFORM_NOT_FOUND" in caplog.text


def test_launch_logs_omit_pii(caplog, client, make_platform):
    """
    The structured launch log carries no claim/PII — only trusted ids.

    The happy-path launch is driven end-to-end; the structured log line
    produced by the real ``log_launch_outcome`` (not mocked) must not contain
    the raw claims (email/sub/sub of the user) beyond the platform key and
    link id.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    jwks = _mock_platform_jwks(platform)

    document = core_factories.DocumentFactory()
    user = core_factories.UserFactory(email="learner@example.com")
    LtiLinkFactory(
        platform_key=platform.key,
        deployment_id="deployment-1",
        resource_link_id="resource-link-1",
        document=document,
        mode="collaborative",
    )
    _prime_launch(nonce="a-valid-nonce", state="a-valid-state")
    token = lti_fixtures.build_id_token(
        issuer=platform.issuer,
        audience=platform.client_id,
        nonce="a-valid-nonce",
        deployment_id="deployment-1",
    )

    with (
        jwks,
        mock.patch("lti.services.identity.resolve_user", return_value=user),
        caplog.at_level(logging.INFO, logger="lti.services.logging"),
    ):
        response = client.post(
            reverse("lti:launch"), {"state": "a-valid-state", "id_token": token}
        )

    assert response.status_code == 302
    message = " ".join(r.getMessage() for r in caplog.records)
    assert "LAUNCH_OK" in message
    assert platform.key in message
    # The email / user id / sub must not leak into the log message.
    assert "learner@example.com" not in message
    assert "id_token" not in message


def test_link_activation_is_logged_and_counted_through_the_helper(
    make_platform, caplog
):
    """
    ``LINK_ACTIVATED`` is a launch outcome like any other: one structured
    line (``platform=`` / ``link_id=``) and a counter sample, both on the
    pending-selection path and on the activation-screen path.
    """
    platform = make_platform(deployment_ids=["deployment-1"])
    user = core_factories.UserFactory()
    document = core_factories.DocumentFactory(users=[(user, "owner")])
    target = f"https://docs.example.com/docs/{document.pk}/"
    claims = {
        "https://purl.imsglobal.org/spec/lti/claim/deployment_id": "deployment-1",
        "https://purl.imsglobal.org/spec/lti/claim/resource_link": {"id": "rl-1"},
        "https://purl.imsglobal.org/spec/lti/claim/roles": [
            "http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor"
        ],
        "https://purl.imsglobal.org/spec/lti/claim/target_link_uri": target,
    }
    request = RequestFactory().post(
        "/api/v1.0/lti/launch/", SERVER_NAME="docs.example.com"
    )
    pending = LtiLinkFactory(
        pending=True,
        platform_key=platform.key,
        deployment_id="deployment-1",
        document=document,
        created_by=user,
    )

    with (
        caplog.at_level("INFO", logger="lti.services.logging"),
        mock.patch("lti.services.logging.record_launch_metric") as metric,
    ):
        outcome = activity_service.resolve_resource_link_activity(
            request, claims, platform, user
        )
        assert outcome["status"] == "resolved"
        link_id = str(outcome["link"].id)
        assert pending.pk == outcome["link"].pk

        claims["https://purl.imsglobal.org/spec/lti/claim/resource_link"] = {
            "id": "rl-2"
        }
        token = activity_service.resolve_resource_link_activity(
            request, claims, platform, user
        )["token"]
        result = activity_service.activate(
            token, "handout", platform_provider=get_platform_provider()
        )

    lines = [
        r.getMessage() for r in caplog.records if "LINK_ACTIVATED" in r.getMessage()
    ]
    assert len(lines) == 2
    assert f"platform={platform.key}" in lines[0]
    assert f"link_id={link_id}" in lines[0]
    assert f"link_id={result['link'].id}" in lines[1]
    assert metric.call_count == 2
    assert all(call.args[0] == "LINK_ACTIVATED" for call in metric.call_args_list)
