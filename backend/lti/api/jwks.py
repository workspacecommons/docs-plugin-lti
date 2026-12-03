"""
LTI tool JWKS endpoint.

``GET /api/v1.0/lti/jwks/`` publishes the tool's public signing key as a
JSON Web Key Set, so an LMS can verify the tokens Docs signs (the deep-linking
``LtiDeepLinkingResponse`` JWT, and any future tool-signed token). The JWKS is
public: verifying a signature needs the key, and the private part is never
exposed (see ``lti.jwt_keys``, which strips it). The ``kid`` is the RFC 7638
thumbprint of the public key, so it is stable until the key rotates and any
consumer can independently recompute it to match the header of our tokens.
"""

from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.views import APIView

from lti.jwt_keys import get_jwk, get_kid


class JwksView(APIView):
    """
    Publish the LTI tool's public JWKS (public endpoint).

    Mounted at ``/api/v1.0/lti/jwks/`` (see ``lti/urls.py``). Like every other
    JWKS in the project it is intentionally unauthenticated: consumers
    verifying our signatures must be able to fetch the public key without
    presenting credentials.
    """

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        """
        Return the JSON Web Key Set of the LTI tool signing key.

        The document follows the RFC 7517 JWKS schema: a ``keys`` array whose
        single entry is the public RSA JWK (``kty``/``n``/``e``) with the
        stable ``kid`` set, so an LMS can select it by the token header's
        ``kid``.
        """
        jwk = get_jwk()
        jwk["kid"] = get_kid()
        return Response({"keys": [jwk]})
