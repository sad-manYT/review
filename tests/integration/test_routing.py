import pytest

from tests.utils import API, auth_header


@pytest.mark.parametrize("method", ["DELETE", "PUT", "POST"])
def test_unsupported_methods_on_users_me_return_405(client, user_tokens, method):
    response = client.request(
        method, f"{API}/users/me", headers=auth_header(user_tokens["access_token"])
    )

    assert response.status_code == 405


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("DELETE", f"{API}/users/not-a-uuid"),
        ("PATCH", f"{API}/users/me/role"),
    ],
)
def test_non_uuid_user_id_is_not_routed(client, admin_tokens, method, path):
    response = client.request(
        method, path, json={"role": "user"}, headers=auth_header(admin_tokens["access_token"])
    )

    assert response.status_code == 404
