"""Outside access (Phase 5): secure cookies on HTTPS, the client's address behind
Pangolin, a login that slows down guessing, and a small rate limiter the device API
shares."""

from __future__ import annotations

import time

from django.conf import settings
from django.contrib.auth import views as auth_views
from django.core.cache import cache
from django.http import HttpRequest


class SecureCookiesMiddleware:
    """Mark every cookie Secure on a request that came in over HTTPS (through Pangolin),
    while plain http on the home network keeps working."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest):
        response = self.get_response(request)
        if request.is_secure():
            for morsel in response.cookies.values():
                morsel["secure"] = True
        return response


def client_ip(request: HttpRequest) -> str:
    """The caller's address. Behind the proxy, the last X-Forwarded-For entry is the one
    the proxy itself added; earlier entries come from the client and can be made up."""
    if getattr(settings, "BEHIND_PROXY", False):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        hops = [h.strip() for h in forwarded.split(",") if h.strip()]
        if hops:
            return hops[-1]
    return request.META.get("REMOTE_ADDR", "") or "unknown"


def hit(key: str, limit: int, window_s: int) -> bool:
    """Count one hit against `key` in a fixed window. False once the limit is passed."""
    bucket = f"rate:{key}:{int(time.time() // window_s)}"
    cache.add(bucket, 0, timeout=window_s + 5)
    try:
        count = cache.incr(bucket)
    except ValueError:  # expired between add and incr
        cache.set(bucket, 1, timeout=window_s + 5)
        count = 1
    return count <= limit


def _fail_key(ip: str) -> str:
    return f"login-fail:{ip}"


def login_locked(ip: str) -> bool:
    return cache.get(_fail_key(ip), 0) >= settings.LOGIN_MAX_FAILURES


def record_login_failure(ip: str) -> None:
    key = _fail_key(ip)
    window = settings.LOGIN_LOCK_MINUTES * 60
    cache.add(key, 0, timeout=window)
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window)


class LoginView(auth_views.LoginView):
    """Django's login, refusing an address after too many wrong passwords."""

    def post(self, request, *args, **kwargs):
        ip = client_ip(request)
        if login_locked(ip):
            context = self.get_context_data(locked_minutes=settings.LOGIN_LOCK_MINUTES)
            return self.render_to_response(context, status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        record_login_failure(client_ip(self.request))
        return super().form_invalid(form)

    def form_valid(self, form):
        cache.delete(_fail_key(client_ip(self.request)))
        return super().form_valid(form)


def access_status(request: HttpRequest) -> list[dict]:
    """The Outside access section of Settings: each safeguard and whether it holds.
    `ok` is True (good), False (needs fixing before going public) or None (fine on
    the home network, needed once public)."""
    public = settings.PUBLIC_URL
    secure_now = request.is_secure()
    return [
        {
            "label": "Public address",
            "value": public.removeprefix("https://") if public else "not set",
            "ok": True if public else None,
            "note": "DAGDA_PUBLIC_URL, the address Pangolin serves.",
        },
        {
            "label": "This visit",
            "value": "HTTPS" if secure_now else "plain HTTP",
            "ok": True if secure_now else None,
            "note": "Through Pangolin it should say HTTPS.",
        },
        {
            "label": "Proxy header",
            "value": "trusted" if settings.BEHIND_PROXY else "ignored",
            "ok": True if settings.BEHIND_PROXY else None,
            "note": "X-Forwarded-Proto from Pangolin marks a visit as HTTPS.",
        },
        {
            "label": "Secure cookies",
            "value": "always" if settings.SECURE_COOKIES else "on HTTPS visits",
            "ok": True,
            "note": "Login cookies never travel over plain HTTP from outside.",
        },
        {
            "label": "Debug",
            "value": "on" if settings.DEBUG else "off",
            "ok": not settings.DEBUG if public else (None if settings.DEBUG else True),
            "note": "Must be off on the public instance (Dagda refuses to start otherwise).",
        },
        {
            "label": "Login lockout",
            "value": f"{settings.LOGIN_MAX_FAILURES} tries / {settings.LOGIN_LOCK_MINUTES} min",
            "ok": True,
            "note": "Per address, after wrong passwords.",
        },
        {
            "label": "Device API",
            "value": f"{settings.API_RATE_PER_MINUTE} / min per token",
            "ok": True,
            "note": "/api/ is the only path Pangolin should let through without its sign-in.",
        },
    ]
