import os

import httpx


API_URL = os.getenv(
    "API_URL",
    "http://127.0.0.1:8000",
).rstrip("/")


def _headers(access_token: str | None) -> dict:
    if not access_token:
        raise ValueError("Please log in before calling the backend.")
    return {"Authorization": f"Bearer {access_token}"}


def login(email: str, password: str) -> dict:
    response = httpx.post(
        f"{API_URL}/auth/login",
        json={"email": email, "password": password},
        timeout=15.0,
    )
    response.raise_for_status()
    return response.json()


def get_me(access_token: str) -> dict:
    response = httpx.get(
        f"{API_URL}/auth/me",
        headers=_headers(access_token),
        timeout=10.0,
    )
    response.raise_for_status()
    return response.json()


def send_message(
    message: str,
    access_token: str,
    conversation_id: str | None = None,
    active_dataset_id: str | None = None,
    active_dataset_table: str | None = None,
) -> dict:
    payload = {
        "message": message,
        "conversation_id": str(conversation_id) if conversation_id else None,
        "dataset_id": str(active_dataset_id) if active_dataset_id else None,
    }
    response = httpx.post(
        f"{API_URL}/chat",
        json=payload,
        headers=_headers(access_token),
        timeout=90.0,
    )
    response.raise_for_status()
    return response.json()


def check_backend_health() -> dict:
    with httpx.Client(timeout=5.0) as client:
        response = client.get(f"{API_URL}/health")
        response.raise_for_status()
        return response.json()


def confirm_mutation(
    pending_id: str,
    dataset_id: str,
    confirmation_token: str,
    access_token: str,
) -> dict:
    response = httpx.post(
        f"{API_URL}/datasets/mutations/confirmation",
        json={
            "pending_id": pending_id,
            "dataset_id": dataset_id,
            "confirmation_token": confirmation_token,
        },
        headers=_headers(access_token),
        timeout=30.0,
    )
    response.raise_for_status()
    return response.json()


def cancel_mutation(
    pending_id: str,
    dataset_id: str,
    access_token: str,
) -> dict:
    response = httpx.post(
        f"{API_URL}/datasets/mutations/cancel",
        json={
            "pending_id": pending_id,
            "dataset_id": dataset_id,
        },
        headers=_headers(access_token),
        timeout=30.0,
    )
    response.raise_for_status()
    return response.json()


def _admin_request(method: str, path: str, access_token: str, **kwargs) -> dict:
    response = httpx.request(
        method, f"{API_URL}{path}", headers=_headers(access_token),
        timeout=20.0, **kwargs,
    )
    response.raise_for_status()
    return response.json()


def list_mcp_clients(access_token: str) -> dict:
    return _admin_request("GET", "/admin/mcp-clients", access_token)


def create_mcp_client(name: str, description: str | None, access_token: str) -> dict:
    return _admin_request("POST", "/admin/mcp-clients", access_token,
                          json={"name": name, "description": description})


def list_org_datasets(access_token: str) -> dict:
    return _admin_request("GET", "/admin/datasets", access_token)


def set_dataset_permissions(client_id: str, dataset_id: str, permissions: dict, access_token: str) -> dict:
    return _admin_request("POST", f"/admin/mcp-clients/{client_id}/datasets/{dataset_id}/permissions",
                          access_token, json=permissions)


def revoke_dataset_permissions(client_id: str, dataset_id: str, access_token: str) -> dict:
    return _admin_request("DELETE", f"/admin/mcp-clients/{client_id}/datasets/{dataset_id}/permissions", access_token)


def rotate_mcp_key(client_id: str, access_token: str) -> dict:
    return _admin_request("POST", f"/admin/mcp-clients/{client_id}/rotate-key", access_token)


def set_mcp_client_status(client_id: str, is_active: bool, access_token: str) -> dict:
    return _admin_request("PATCH", f"/admin/mcp-clients/{client_id}/status", access_token,
                          json={"is_active": is_active})


def list_employees(access_token: str) -> dict:
    return _admin_request("GET", "/admin/employees", access_token)


def create_employee(email: str, password: str, role: str, access_token: str) -> dict:
    return _admin_request("POST", "/auth/users", access_token,
                          json={"email": email, "password": password, "role": role})


def set_employee_status(employee_id: str, is_active: bool, access_token: str) -> dict:
    return _admin_request("PATCH", f"/admin/employees/{employee_id}/status", access_token,
                          json={"is_active": is_active})
