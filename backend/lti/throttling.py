"""
Rate limits of the LTI endpoints.

The launch endpoints are anonymous Django views, which the DRF throttling does
not reach: :class:`ThrottledViewMixin` applies the same scoped rates to them,
so every LTI endpoint is limited through ``DEFAULT_THROTTLE_RATES`` like the
rest of the API.
"""

import math

from django.http import HttpResponse

from lasuite.drf.throttling import MonitoredScopedRateThrottle


class ThrottledViewMixin:
    """
    Refuse with a 429 the requests over the rate of ``throttle_scope``.

    The rate is counted per user when the request is authenticated, per client
    address otherwise, exactly like the DRF scoped throttle.
    """

    throttle_scope = None

    def dispatch(self, request, *args, **kwargs):
        """Check the rate before running the view."""
        throttle = MonitoredScopedRateThrottle()
        if not throttle.allow_request(request, self):
            response = HttpResponse(
                "Too many requests, please try again later.",
                status=429,
                content_type="text/plain",
            )
            wait = throttle.wait()
            if wait is not None:
                response["Retry-After"] = str(math.ceil(wait))
            return response
        return super().dispatch(request, *args, **kwargs)
