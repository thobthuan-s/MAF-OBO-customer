from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TENANT = "11111111-1111-1111-1111-111111111111"
BOT = "22222222-2222-2222-2222-222222222222"
UAMI = "33333333-3333-3333-3333-333333333333"
BLUEPRINT = "44444444-4444-4444-4444-444444444444"
AGENT_IDENTITY = "55555555-5555-5555-5555-555555555555"

os.environ.update(
    {
        "TENANT_ID": TENANT,
        "BLUEPRINT_APP_ID": BLUEPRINT,
        "AGENT_IDENTITY_APP_ID": AGENT_IDENTITY,
        "MANAGED_IDENTITY_CLIENT_ID": UAMI,
        "AZURE_OPENAI_ENDPOINT": "https://example.openai.azure.com/",
        "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID": BOT,
        "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__TENANTID": TENANT,
        "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__AUTHTYPE": "FederatedCredentials",
        "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__FEDERATEDCLIENTID": UAMI,
        "CONNECTIONSMAP__0__SERVICEURL": "*",
        "CONNECTIONSMAP__0__CONNECTION": "SERVICE_CONNECTION",
        "AGENTAPPLICATION__USERAUTHORIZATION__HANDLERS__SSO__SETTINGS__AZUREBOTOAUTHCONNECTIONNAME": "MafObo",
    }
)


def fake_jwt(**claims: str) -> str:
    def part(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(claims)}.sig"
