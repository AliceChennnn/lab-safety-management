from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.utils.cache import patch_vary_headers
from django.utils.functional import SimpleLazyObject
from django.views.decorators.debug import sensitive_variables

from common.client_ip import resolve_client_ip
from common.context import RequestContext
from common.exceptions import AuthRequired

from .permissions import _session_for_key, _session_owner, require_authenticated
from .services import LoginRequest


def request_metadata(request):
    return request.auth_metadata


def request_context(request):
    if not request.user.is_authenticated:
        raise AuthRequired()
    metadata = request_metadata(request)
    return RequestContext(request.user.pk, metadata.previous_session_key,
                          metadata.request_id, metadata.source_ip)


def _request_user(metadata):
    user_id = _session_owner(_session_for_key(metadata.previous_session_key))
    if user_id is None:
        return AnonymousUser()
    ctx = RequestContext(user_id, metadata.previous_session_key, metadata.request_id, metadata.source_ip)
    try:
        return require_authenticated(ctx)
    except AuthRequired:
        return AnonymousUser()


class AuthenticationSessionMiddleware:
    """Attach the current identity without saving any session at response time."""

    def __init__(self, get_response):
        self.get_response = get_response

    @sensitive_variables("key", "metadata")
    def __call__(self, request):
        source_ip = resolve_client_ip(
            request.META.get("REMOTE_ADDR", ""),
            request.META.get("HTTP_X_LAB_SAFETY_CLIENT_IP"),
            getattr(settings, "TRUSTED_PROXY_IPS", ()),
        )
        key = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
        metadata = LoginRequest(uuid4().hex, source_ip, key)
        request.auth_metadata = metadata
        request.session = SessionStore(session_key=key)
        request.user = SimpleLazyObject(lambda: _request_user(metadata))
        response = self.get_response(request)
        # A late response must not delete the cookie from a concurrent new login.
        patch_vary_headers(response, ("Cookie",))
        return response
