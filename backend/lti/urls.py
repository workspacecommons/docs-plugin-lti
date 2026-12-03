"""
URL configuration for the LTI application.

Mounted at ``/api/<version>/lti/`` (namespace ``lti``) by Docs, which installs
the application as a third-party application: the OIDC login initiation, the
launch ``form_post`` handler, the activation of a copied activity, the tool's
public keys and deep linking.
"""

from django.urls import path

from lti import views
from lti.api.deep_link import DeepLinkCreateView, DeepLinkDocumentsView
from lti.api.jwks import JwksView

app_name = "lti"

urlpatterns = [
    path("login/", views.LoginView.as_view(), name="login"),
    path("launch/", views.LaunchView.as_view(), name="launch"),
    path("activate/", views.ActivateView.as_view(), name="activate"),
    path("jwks/", JwksView.as_view(), name="jwks"),
    # Deep linking: the document list of the activity picker, and the action
    # building the signed LtiDeepLinkingResponse, authenticated by the session
    # opened at the LtiDeepLinkingRequest launch.
    path(
        "deep-link/documents/",
        DeepLinkDocumentsView.as_view(),
        name="deep-link-documents",
    ),
    path("deep-link/", DeepLinkCreateView.as_view(), name="deep-link"),
]
