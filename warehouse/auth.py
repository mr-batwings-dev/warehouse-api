from datetime import timedelta

from django.utils import timezone
from rest_framework import exceptions
from rest_framework.authentication import TokenAuthentication
from rest_framework.permissions import BasePermission

from .models import AuthToken, User

TOKEN_TTL = timedelta(hours=12)


class ExpiringTokenAuthentication(TokenAuthentication):
    """`Authorization: Token <key>`; tokens expire after TOKEN_TTL."""

    model = AuthToken

    def authenticate_credentials(self, key):
        user, token = super().authenticate_credentials(key)  # also rejects inactive users
        if token.created < timezone.now() - TOKEN_TTL:
            token.delete()
            raise exceptions.AuthenticationFailed("Session expired. Please log in again.")
        return user, token


def role_permission(*roles):
    class HasRole(BasePermission):
        message = "Your role does not allow this action."

        def has_permission(self, request, view):
            return bool(request.user and request.user.is_authenticated and request.user.role in roles)

    return HasRole


IsAdmin = role_permission(User.Role.ADMIN)
CanOperateStock = role_permission(User.Role.ADMIN, User.Role.TECHNICIAN)
CanAudit = role_permission(User.Role.ADMIN, User.Role.AUDITOR)
