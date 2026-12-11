import os
import secrets

import requests
import schemathesis

BASE_URL = os.environ["FUZZ_BASE_URL"].rstrip("/")
MODE = os.environ.get("FUZZ_MODE", "admin")
ADMIN_CREDENTIALS = {
    "email": os.environ["FUZZ_EMAIL"],
    "password": os.environ["FUZZ_PASSWORD"],
}


def register_disposable_user() -> dict[str, str]:
    suffix = secrets.token_hex(6)
    credentials = {
        "email": f"fuzz-{suffix}@example.com",
        "username": f"fuzz_{suffix}",
        "password": f"Fuzz{secrets.token_hex(8)}9",
    }
    response = requests.post(f"{BASE_URL}/api/v1/auth/register", json=credentials, timeout=15)
    response.raise_for_status()
    return credentials


def login(credentials: dict[str, str]) -> requests.Response:
    return requests.post(
        f"{BASE_URL}/api/v1/auth/login",
        json={"email": credentials["email"], "password": credentials["password"]},
        timeout=15,
    )


state = {"credentials": ADMIN_CREDENTIALS if MODE == "admin" else register_disposable_user()}


@schemathesis.auth(refresh_interval=300)
class FuzzTokenAuth:
    def get(self, case, ctx):
        response = login(state["credentials"])
        if response.status_code == 401:
            state["credentials"] = register_disposable_user()
            response = login(state["credentials"])
        response.raise_for_status()
        return response.json()["access_token"]

    def set(self, case, data, ctx):
        case.headers = case.headers or {}
        case.headers["Authorization"] = f"Bearer {data}"
