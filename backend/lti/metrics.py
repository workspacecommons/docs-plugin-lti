"""
Prometheus metrics of the LTI application.

Only imported when the metrics are enabled (``PROMETHEUS_METRICS_ENABLED``,
see ``lti.services.logging``), like ``core.metrics``, which serves them on
/metrics with every other metric of the application.
"""

from prometheus_client import Counter

# One counter per LTI launch outcome (DO NOT put a document or user id here;
# the labels are the configured ``platform`` key and the stable reason code
# from ``lti.enums.LaunchReason``, so no identifier leaves the application
# through a label -- the rule of ``core.metrics``).
LTI_LAUNCH_OUTCOMES = Counter(
    "docs_lti_launch_outcomes_total",
    "LTI 1.3 launch outcomes, labelled by platform key and reason code",
    ["platform", "reason"],
)
