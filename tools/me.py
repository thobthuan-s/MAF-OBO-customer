"""Profile tool: Microsoft Graph /me as the signed-in user (proves the OBO chain end to end)."""

from __future__ import annotations

import json

import httpx
from agent_framework import tool

from user_context import SignInRequired, graph_token

_SELECT = "displayName,userPrincipalName,mail,jobTitle,department,officeLocation"


@tool(description="Get the signed-in user's own profile from Microsoft Graph (name, UPN, job title, department).")
async def get_my_profile() -> str:
    try:
        token = await graph_token()
    except SignInRequired:
        return json.dumps({"error": "The user isn't signed in, so their profile can't be read."})
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(
            f"https://graph.microsoft.com/v1.0/me?$select={_SELECT}",
            headers={"Authorization": f"Bearer {token}"},
        )
    if response.status_code != 200:
        return json.dumps({"error": f"Graph returned {response.status_code}"})
    return json.dumps({k: v for k, v in response.json().items() if not k.startswith("@")})
