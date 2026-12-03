"""
Rate limits of the LTI endpoints.

The anonymous Django views (login, launch, activation) get the DRF scoped
rates through ``ThrottledViewMixin``; the API views use ``throttle_scope``.
"""

from unittest import mock

from django.core.cache import cache
from django.urls import reverse

import pytest
from lasuite.drf.throttling import MonitoredScopedRateThrottle
from rest_framework.test import APIClient

from core.factories import UserFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(name="rate")
def rate_fixture(settings):
    """Set the rate of a scope to 2 per minute for one test."""
    rates = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
    saved = dict(rates)
    cache.clear()

    def _rate(scope):
        rates[scope] = "2/minute"

    yield _rate
    rates.clear()
    rates.update(saved)
    cache.clear()


@pytest.mark.parametrize("name", ["login", "launch", "activate"])
def test_launch_endpoints_are_rate_limited_per_address(rate, name):
    """
    The third request of an address in a minute is refused with a 429
    telling the client when to retry, whatever the request carries.
    """
    rate("lti_launch")
    client = APIClient()
    url = reverse(f"lti:{name}")

    assert client.post(url).status_code != 429
    assert client.post(url).status_code != 429
    response = client.post(url)

    assert response.status_code == 429
    assert int(response["Retry-After"]) > 0
    other_address = client.post(url, REMOTE_ADDR="10.0.0.2")
    assert other_address.status_code != 429


def test_refusal_without_a_known_wait_has_no_retry_after(rate):
    """When the throttle cannot tell how long to wait, no Retry-After is sent."""
    rate("lti_launch")
    client = APIClient()
    url = reverse("lti:login")
    client.post(url)
    client.post(url)

    with mock.patch.object(MonitoredScopedRateThrottle, "wait", return_value=None):
        response = client.post(url)

    assert response.status_code == 429
    assert "Retry-After" not in response


def test_deep_link_api_is_rate_limited_per_user(rate):
    """Deep linking creates documents: limited per user, not per address."""
    rate("lti_deep_link")
    url = "/api/v1.0/lti/deep-link/documents/"
    client = APIClient()
    client.force_login(UserFactory())

    for _ in range(2):
        assert client.get(url).status_code == 403  # no deep-link session
    assert client.get(url).status_code == 429

    other = APIClient()
    other.force_login(UserFactory())
    assert other.get(url).status_code == 403
