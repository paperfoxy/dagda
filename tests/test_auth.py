import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db


def test_dashboard_redirects_to_login_when_logged_out(client):
    response = client.get(reverse("dashboard"))
    assert response.status_code == 302
    assert response.url.startswith(reverse("login"))


def test_login_page_is_public(client):
    response = client.get(reverse("login"))
    assert response.status_code == 200
    assert b"Log in" in response.content


def test_login_then_dashboard(client, django_user_model):
    django_user_model.objects.create_user(username="ben", password="a-long-test-password")
    response = client.post(
        reverse("login"), {"username": "ben", "password": "a-long-test-password"}
    )
    assert response.status_code == 302
    assert response.url == reverse("dashboard")

    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    assert b"What happened?" in response.content


def test_wrong_password_is_rejected(client, django_user_model):
    django_user_model.objects.create_user(username="ben", password="a-long-test-password")
    response = client.post(reverse("login"), {"username": "ben", "password": "nope"})
    assert response.status_code == 200
    assert b"didn't match" in response.content


def test_logout_requires_post_and_logs_out(client, django_user_model):
    user = django_user_model.objects.create_user(username="ben", password="x")
    client.force_login(user)
    response = client.post(reverse("logout"))
    assert response.status_code == 302
    assert client.get(reverse("dashboard")).status_code == 302


def test_healthz_is_public(client):
    response = client.get(reverse("healthz"))
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_admin_requires_login(client):
    response = client.get("/admin/")
    assert response.status_code == 302
