"""Shared helpers for test suites."""
from rest_framework.test import APIRequestFactory, force_authenticate


class AuthenticatedRequestFactory(APIRequestFactory):
    """APIRequestFactory whose requests are already logged in as the given user."""

    def __init__(self, user, **defaults):
        super().__init__(**defaults)
        self.user = user

    def request(self, **kwargs):
        request = super().request(**kwargs)
        force_authenticate(request, user=self.user)
        return request
