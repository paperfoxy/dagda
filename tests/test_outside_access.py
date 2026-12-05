"""Phase 5: running behind Pangolin."""

from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import reverse

from dagda.security import SecureCookiesMiddleware, client_ip


def test_cookies_are_secure_on_https_only():
    def view(request):
        response = HttpResponse()
        response.set_cookie("sessionid", "x")
        return response

    middleware = SecureCookiesMiddleware(view)
    rf = RequestFactory()
    assert middleware(rf.get("/", secure=True)).cookies["sessionid"]["secure"] is True
    assert not middleware(rf.get("/")).cookies["sessionid"]["secure"]


def test_client_ip_behind_proxy_takes_the_proxys_entry(settings):
    rf = RequestFactory()
    request = rf.get("/", HTTP_X_FORWARDED_FOR="6.6.6.6, 1.2.3.4", REMOTE_ADDR="127.0.0.1")
    settings.BEHIND_PROXY = False
    assert client_ip(request) == "127.0.0.1"
    settings.BEHIND_PROXY = True
    assert client_ip(request) == "1.2.3.4"


def test_login_locks_after_too_many_wrong_passwords(client, user, settings):
    settings.LOGIN_MAX_FAILURES = 3
    for _ in range(3):
        client.post(reverse("login"), {"username": "ben", "password": "nope"})
    response = client.post(
        reverse("login"), {"username": "ben", "password": "a-long-test-password"}
    )
    assert response.status_code == 429
    assert "Too many wrong passwords" in response.content.decode()


def test_right_password_clears_failures(client, user, settings):
    settings.LOGIN_MAX_FAILURES = 3
    for _ in range(2):
        client.post(reverse("login"), {"username": "ben", "password": "nope"})
    ok = client.post(reverse("login"), {"username": "ben", "password": "a-long-test-password"})
    assert ok.status_code == 302


def test_settings_show_outside_access(logged_in):
    page = logged_in.get(reverse("settings")).content.decode()
    assert 'id="st-access"' in page and 'id="st-alerts"' in page and 'id="st-devices"' in page
    assert 'href="#st-access"' in page
