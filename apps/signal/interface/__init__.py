"""Signal Interface Package"""

from django.core.exceptions import PermissionDenied
from django.http import HttpRequest
from rest_framework.request import Request


def signal_reader_id(request: HttpRequest | Request) -> int | None:
    """Scope ordinary reads to the authenticated principal, preserving staff management."""
    user = request.user
    if not user.is_authenticated or not user.is_active:
        raise PermissionDenied
    user_id = user.pk
    if type(user_id) is not int or user_id <= 0:
        raise PermissionDenied
    return None if user.is_staff else user_id
