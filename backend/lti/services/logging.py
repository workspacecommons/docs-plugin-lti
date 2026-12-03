"""
Structured logging and measurement of LTI launch outcomes.

Every LTI login/launch outcome is reported the same way so it is
machine-greppable and measurable without parsing prose:

- one structured log line per outcome, with the reason code (see
  ``lti.enums.LaunchReason``), the platform key and the link id as fields;
  never the raw ``id_token``, the claims, or any PII beyond the already
  bound platform/link identifiers;
- when the opt-in Prometheus facility is enabled, a counter labelled by
  platform and reason in ``lti.metrics`` -- the same no-dependency
  connector pattern as ``core.instrumentation`` (check the setting, then
  lazily import the metrics), so this module never depends on
  ``prometheus_client`` directly and is a no-op when metrics are off.
"""

import logging

from django.conf import settings

logger = logging.getLogger(__name__)


def record_launch_metric(reason, platform_key=""):
    """
    Increment the LTI launch-outcome counter, when metrics are enabled.

    A no-op when ``PROMETHEUS_METRICS_ENABLED`` is off (the default), matching
    ``core.instrumentation``'s contract. Labels carry only the configured
    platform key and the stable reason code -- never a document or user id.
    """
    if not settings.PROMETHEUS_METRICS_ENABLED:
        return

    # pylint: disable-next=import-outside-toplevel
    from lti import metrics  # noqa: PLC0415

    metrics.LTI_LAUNCH_OUTCOMES.labels(
        platform=platform_key or "",
        reason=str(reason),
    ).inc()


def log_launch_outcome(
    reason,
    *,
    platform_key="",
    link_id=None,
    level=logging.INFO,
):
    """
    Emit one structured log line for an LTI launch outcome and measure it.

    :param reason: a :class:`lti.enums.LaunchReason` value.
    :param platform_key: the launching platform's configured key (``""`` when
        unknown, e.g. a state/signature failure before the platform is
        resolved).
    :param link_id: the resolved :class:`lti.models.LtiLink` id (``None``
        when the launch never resolved an activity).
    :param level: the log level (``INFO`` for a normal/expected outcome,
        ``WARNING`` for a refused/blocked one).
    """
    logger.log(
        level,
        "LTI launch outcome reason=%s platform=%s link_id=%s",
        reason,
        platform_key or "",
        link_id or "",
    )
    record_launch_metric(reason, platform_key)
