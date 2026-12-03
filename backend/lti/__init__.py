"""
LTI 1.3 tool integration for Docs.

Optional, self-contained Django application implementing the LTI 1.3 Tool
specification, installed by Docs as a third-party application (see
``lti.conf``). Not installed, it is inert: not imported, no routes, no
migrations discovered.

Import direction: ``lti`` may import ``core``; nothing under ``core`` may
import ``lti``. ``lti`` grants a request its access with
``User.grant_access`` and confines it through the generic
``API_EXTRA_PERMISSION_CLASSES`` setting.
"""
