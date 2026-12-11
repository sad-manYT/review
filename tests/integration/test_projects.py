import uuid

import pytest

from tests.utils import API, add_member, auth_header, create_project, create_user


@pytest.fixture
def owner(client):
    return create_user(client, "owner")


@pytest.fixture
def stranger(client):
    return create_user(client, "stranger")


@pytest.fixture
def project(client, owner):
    return create_project(client, owner)


def test_transfer_ownership_updates_roles_and_allows_deactivation(
    client, owner, project, admin_tokens
):
    successor = create_user(client, "successor")
    member = add_member(client, owner, project["id"], "successor", "viewer")
    assert member.status_code == 201
    successor_id = member.json()["user_id"]
    path = f"{API}/projects/{project['id']}"
    owner_headers = auth_header(owner["access_token"])
    successor_headers = auth_header(successor["access_token"])
    admin_headers = auth_header(admin_tokens["access_token"])
    deactivate = f"{API}/users/{project['owner_id']}"

    assert client.delete(deactivate, headers=admin_headers).status_code == 409
    response = client.post(
        f"{path}/transfer-ownership", json={"new_owner_id": successor_id}, headers=owner_headers
    )
    assert response.status_code == 200
    assert response.json()["owner_id"] == successor_id
    assert response.json()["my_role"] == "editor"
    assert client.patch(path, json={"title": "Denied"}, headers=owner_headers).status_code == 403
    assert (
        client.patch(path, json={"title": "Transferred"}, headers=successor_headers).status_code
        == 200
    )
    assert client.delete(deactivate, headers=admin_headers).status_code == 204
    assert client.get(path, headers=successor_headers).json()["my_role"] == "owner"


def test_only_owner_can_transfer_project(client, owner, project):
    editor = create_user(client, "editor")
    member = add_member(client, owner, project["id"], "editor", "editor")
    assert member.status_code == 201
    path = f"{API}/projects/{project['id']}"
    response = client.post(
        f"{path}/transfer-ownership",
        json={"new_owner_id": member.json()["user_id"]},
        headers=auth_header(editor["access_token"]),
    )
    assert response.status_code == 403
    assert (
        client.get(path, headers=auth_header(owner["access_token"])).json()["owner_id"]
        == (project["owner_id"])
    )


@pytest.mark.parametrize("target", ["self", "nonmember", "inactive"])
def test_owner_cannot_transfer_to_ineligible_user(client, owner, project, admin_tokens, target):
    new_owner_id = project["owner_id"]
    if target != "self":
        candidate = create_user(client, "candidate")
        candidate_headers = auth_header(candidate["access_token"])
        new_owner_id = client.get(f"{API}/users/me", headers=candidate_headers).json()["id"]
    if target == "inactive":
        assert add_member(client, owner, project["id"], "candidate", "editor").status_code == 201
        assert (
            client.delete(
                f"{API}/users/{new_owner_id}", headers=auth_header(admin_tokens["access_token"])
            ).status_code
            == 204
        )

    path = f"{API}/projects/{project['id']}"
    headers = auth_header(owner["access_token"])
    response = client.post(
        f"{path}/transfer-ownership", json={"new_owner_id": new_owner_id}, headers=headers
    )
    assert response.status_code == 400
    assert client.get(path, headers=headers).json()["owner_id"] == project["owner_id"]


def test_create_project_makes_creator_owner(client, owner):
    response = client.post(
        f"{API}/projects",
        json={"title": "  Курсовая  ", "description": "Описание"},
        headers=auth_header(owner["access_token"]),
    )

    assert response.status_code == 201
    body = response.json()
    assert body["title"] == "Курсовая"
    assert body["my_role"] == "owner"


def test_create_project_requires_authentication(client):
    response = client.post(f"{API}/projects", json={"title": "Проект"})

    assert response.status_code == 401


@pytest.mark.parametrize(
    "payload",
    [
        {"title": "   "},
        {"title": "a" * 201},
        {"title": "bad\u0000title"},
        {"title": "Проект", "owner_id": str(uuid.uuid4())},
    ],
)
def test_create_project_rejects_invalid_data(client, owner, payload):
    response = client.post(
        f"{API}/projects", json=payload, headers=auth_header(owner["access_token"])
    )

    assert response.status_code == 422


def test_list_contains_only_own_projects(client, owner, stranger, project):
    create_project(client, stranger, title="Чужой проект")

    response = client.get(f"{API}/projects", headers=auth_header(owner["access_token"]))

    body = response.json()
    assert response.status_code == 200
    assert body["total"] == 1
    assert body["items"][0]["id"] == project["id"]


def test_foreign_project_is_hidden(client, stranger, project):
    response = client.get(
        f"{API}/projects/{project['id']}", headers=auth_header(stranger["access_token"])
    )

    assert response.status_code == 404


def test_unknown_project_returns_not_found(client, owner):
    response = client.get(
        f"{API}/projects/{uuid.uuid4()}", headers=auth_header(owner["access_token"])
    )

    assert response.status_code == 404


def test_invalid_project_id_is_rejected(client, owner):
    response = client.get(f"{API}/projects/not-a-uuid", headers=auth_header(owner["access_token"]))

    assert response.status_code == 422


def test_owner_can_update_project(client, owner, project):
    response = client.patch(
        f"{API}/projects/{project['id']}",
        json={"title": "Новое название", "description": None},
        headers=auth_header(owner["access_token"]),
    )

    assert response.status_code == 200
    assert response.json()["title"] == "Новое название"
    assert response.json()["description"] is None


def test_project_title_cannot_be_null(client, owner, project):
    response = client.patch(
        f"{API}/projects/{project['id']}",
        json={"title": None},
        headers=auth_header(owner["access_token"]),
    )

    assert response.status_code == 422


def test_editor_cannot_update_or_delete_project(client, owner, project):
    editor = create_user(client, "editor")
    add_member(client, owner, project["id"], "editor", "editor")

    update = client.patch(
        f"{API}/projects/{project['id']}",
        json={"title": "Взлом"},
        headers=auth_header(editor["access_token"]),
    )
    delete = client.delete(
        f"{API}/projects/{project['id']}", headers=auth_header(editor["access_token"])
    )

    assert update.status_code == 403
    assert delete.status_code == 403


def test_owner_can_delete_project(client, owner, project):
    response = client.delete(
        f"{API}/projects/{project['id']}", headers=auth_header(owner["access_token"])
    )
    after = client.get(
        f"{API}/projects/{project['id']}", headers=auth_header(owner["access_token"])
    )

    assert response.status_code == 204
    assert after.status_code == 404


def test_owner_can_add_member(client, owner, project):
    viewer = create_user(client, "viewer")

    response = add_member(client, owner, project["id"], "viewer", "viewer")
    shared = client.get(
        f"{API}/projects/{project['id']}", headers=auth_header(viewer["access_token"])
    )

    assert response.status_code == 201
    assert shared.status_code == 200
    assert shared.json()["my_role"] == "viewer"


def test_members_list_contains_owner_and_member(client, owner, project):
    create_user(client, "viewer")
    add_member(client, owner, project["id"], "viewer", "viewer")

    response = client.get(
        f"{API}/projects/{project['id']}/members", headers=auth_header(owner["access_token"])
    )

    roles = {member["username"]: member["role"] for member in response.json()}
    assert roles == {"owner": "owner", "viewer": "viewer"}


def test_member_cannot_be_added_twice(client, owner, project):
    create_user(client, "viewer")
    add_member(client, owner, project["id"], "viewer", "viewer")

    response = add_member(client, owner, project["id"], "viewer", "editor")

    assert response.status_code == 409


def test_unknown_user_cannot_be_added(client, owner, project):
    response = add_member(client, owner, project["id"], "nobody", "viewer")

    assert response.status_code == 404


def test_second_owner_cannot_be_added(client, owner, project):
    create_user(client, "viewer")

    response = add_member(client, owner, project["id"], "viewer", "owner")

    assert response.status_code == 422


def test_editor_cannot_add_members(client, owner, project):
    editor = create_user(client, "editor")
    create_user(client, "viewer")
    add_member(client, owner, project["id"], "editor", "editor")

    response = add_member(client, editor, project["id"], "viewer", "viewer")

    assert response.status_code == 403


def test_owner_can_remove_member(client, owner, project):
    viewer = create_user(client, "viewer")
    member = add_member(client, owner, project["id"], "viewer", "viewer").json()

    response = client.delete(
        f"{API}/projects/{project['id']}/members/{member['user_id']}",
        headers=auth_header(owner["access_token"]),
    )
    after = client.get(
        f"{API}/projects/{project['id']}", headers=auth_header(viewer["access_token"])
    )

    assert response.status_code == 204
    assert after.status_code == 404


def test_member_can_leave_project(client, owner, project):
    viewer = create_user(client, "viewer")
    member = add_member(client, owner, project["id"], "viewer", "viewer").json()

    response = client.delete(
        f"{API}/projects/{project['id']}/members/{member['user_id']}",
        headers=auth_header(viewer["access_token"]),
    )

    assert response.status_code == 204


def test_member_cannot_remove_other_members(client, owner, project):
    viewer = create_user(client, "viewer")
    create_user(client, "editor")
    add_member(client, owner, project["id"], "viewer", "viewer")
    editor = add_member(client, owner, project["id"], "editor", "editor").json()

    response = client.delete(
        f"{API}/projects/{project['id']}/members/{editor['user_id']}",
        headers=auth_header(viewer["access_token"]),
    )

    assert response.status_code == 403


def test_owner_cannot_be_removed(client, owner, project):
    response = client.delete(
        f"{API}/projects/{project['id']}/members/{project['owner_id']}",
        headers=auth_header(owner["access_token"]),
    )

    assert response.status_code == 400
