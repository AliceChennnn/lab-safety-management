from ipaddress import ip_address
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.utils.cache import patch_vary_headers
from django.utils.functional import SimpleLazyObject
from django.views.decorators.debug import sensitive_variables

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


def clear_session_cookie(response):
    response.delete_cookie(settings.SESSION_COOKIE_NAME, path=settings.SESSION_COOKIE_PATH,
                           domain=settings.SESSION_COOKIE_DOMAIN, samesite="Lax")
    return response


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
        try:
            source_ip = str(ip_address(ip_address(request.META.get("REMOTE_ADDR", "")).packed))
        except ValueError:
            source_ip = None
        key = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
        metadata = LoginRequest(uuid4().hex, source_ip, key)
        request.auth_metadata = metadata
        request.auth_session_invalid = False
        request.session = SessionStore(session_key=key)

        def current_user():
            user = _request_user(metadata)
            request.auth_session_invalid = key is not None and not user.is_authenticated
            return user

        request.user = SimpleLazyObject(current_user)
        response = self.get_response(request)
        if (request.auth_session_invalid and response.status_code < 500
                and settings.SESSION_COOKIE_NAME not in response.cookies):
            clear_session_cookie(response)
        patch_vary_headers(response, ("Cookie",))
        return response
