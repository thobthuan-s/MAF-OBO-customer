"""Entra Agent ID two-step on-behalf-of exchange.

T1: the Blueprint authenticates (managed identity federated credential, or a secret locally) and asks for an
``api://AzureADTokenExchange`` token for the Agent Identity (``fmi_path``).
T2: the Agent Identity uses T1 as its client assertion in a standard OBO request with the user's token.
Classic single-step OBO is rejected for AgenticApp blueprints (AADSTS82002), so the SDK's built-in OBO isn't used.

``agent_app_token`` is the app-only variant (T2 = client_credentials) used by the Agent 365 observability exporter.
It is synchronous because the exporter resolves tokens on its background export thread.
"""

from __future__ import annotations

import hashlib
import threading
import time

import httpx
from azure.identity import ManagedIdentityCredential as SyncManagedIdentityCredential
from azure.identity.aio import ManagedIdentityCredential

from config import settings

FIC_SCOPE = "api://AzureADTokenExchange/.default"
_JWT_BEARER = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
_OBO_GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"

_cache: dict[str, tuple[str, float]] = {}
_managed_identity: ManagedIdentityCredential | None = None


def _cached(key: str) -> str | None:
    hit = _cache.get(key)
    return hit[0] if hit and hit[1] > time.time() + 60 else None


def _store(key: str, payload: dict) -> str:
    token = payload["access_token"]
    _cache[key] = (token, time.time() + int(payload.get("expires_in", 3600)))
    return token


def _check_settings() -> None:
    missing = [
        name
        for name, value in {
            "TENANT_ID": settings.tenant_id,
            "BLUEPRINT_APP_ID": settings.blueprint_app_id,
            "AGENT_IDENTITY_APP_ID": settings.agent_identity_app_id,
        }.items()
        if not value
    ]
    if missing:
        raise RuntimeError(f"Missing Agent ID settings: {', '.join(missing)}")


async def _blueprint_credential() -> dict[str, str]:
    global _managed_identity
    if settings.managed_identity_client_id:
        _managed_identity = _managed_identity or ManagedIdentityCredential(client_id=settings.managed_identity_client_id)
        assertion = await _managed_identity.get_token(FIC_SCOPE)
        return {"client_assertion_type": _JWT_BEARER, "client_assertion": assertion.token}
    if settings.blueprint_secret:
        return {"client_secret": settings.blueprint_secret}
    raise RuntimeError("No Blueprint credential: set MANAGED_IDENTITY_CLIENT_ID (Azure) or BLUEPRINT_SECRET (local)")


def _token_url() -> str:
    return f"https://login.microsoftonline.com/{settings.tenant_id}/oauth2/v2.0/token"


def _parse_token_response(response: httpx.Response) -> dict:
    if response.status_code != 200:
        try:
            error = response.json()
            detail = f"{error.get('error')}: {str(error.get('error_description', ''))[:300]}"
        except ValueError:
            detail = response.text[:300]
        raise RuntimeError(f"Token request failed ({response.status_code}) {detail}")
    return response.json()


async def _post_token(body: dict[str, str]) -> dict:
    async with httpx.AsyncClient(timeout=30) as client:
        return _parse_token_response(await client.post(_token_url(), data=body))


def _t1_body() -> dict[str, str]:
    return {
        "client_id": settings.blueprint_app_id,
        "scope": FIC_SCOPE,
        "fmi_path": settings.agent_identity_app_id,
        "grant_type": "client_credentials",
    }


_sync_managed_identity: SyncManagedIdentityCredential | None = None
_sync_lock = threading.Lock()


def agent_app_token(scope: str) -> str:
    """App-only token for ``scope`` as the Agent Identity (Blueprint T1 → Agent Identity client_credentials)."""

    _check_settings()
    key = f"app|{scope}"
    with _sync_lock:
        if cached := _cached(key):
            return cached
        global _sync_managed_identity
        if settings.managed_identity_client_id:
            _sync_managed_identity = _sync_managed_identity or SyncManagedIdentityCredential(
                client_id=settings.managed_identity_client_id
            )
            credential = {
                "client_assertion_type": _JWT_BEARER,
                "client_assertion": _sync_managed_identity.get_token(FIC_SCOPE).token,
            }
        elif settings.blueprint_secret:
            credential = {"client_secret": settings.blueprint_secret}
        else:
            raise RuntimeError("No Blueprint credential: set MANAGED_IDENTITY_CLIENT_ID (Azure) or BLUEPRINT_SECRET (local)")
        with httpx.Client(timeout=30) as client:
            t1 = _parse_token_response(client.post(_token_url(), data={**_t1_body(), **credential}))["access_token"]
            t2_body = {
                "client_id": settings.agent_identity_app_id,
                "scope": scope,
                "client_assertion_type": _JWT_BEARER,
                "client_assertion": t1,
                "grant_type": "client_credentials",
            }
            return _store(key, _parse_token_response(client.post(_token_url(), data=t2_body)))


async def obo_token(user_assertion: str, scope: str) -> str:
    """Token for ``scope`` on behalf of the user who owns ``user_assertion`` (audience = Blueprint)."""

    _check_settings()
    key = "|".join(("obo", scope, hashlib.sha256(user_assertion.encode()).hexdigest()[:16]))
    if cached := _cached(key):
        return cached

    t1 = (await _post_token({**_t1_body(), **await _blueprint_credential()}))["access_token"]
    t2_body = {
        "client_id": settings.agent_identity_app_id,
        "scope": scope,
        "client_assertion_type": _JWT_BEARER,
        "client_assertion": t1,
        "grant_type": _OBO_GRANT,
        "assertion": user_assertion,
        "requested_token_use": "on_behalf_of",
    }
    return _store(key, await _post_token(t2_body))
