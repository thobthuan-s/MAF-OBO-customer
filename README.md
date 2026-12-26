# MAF-OBO — Agent Framework agent acting on behalf of the user, with News, Work IQ (mail, SharePoint) and Purview

A Teams **custom engine agent** built on **Microsoft Agent Framework (MAF)**:
- **Acts as the user:** every Microsoft Graph and Work IQ call runs **as the signed-in user**, through the Entra Agent ID two-step OBO exchange.
- **Purview:** prompts, tool data and responses are checked with MAF's own `PurviewChatPolicyMiddleware`, wrapped so each message is sent to Purview once per conversation (`purview_delta.py`).
- **Deploy:** follow the [quick start](#deploy-to-another-tenant-azd) to create the Azure and Entra resources, publish the app and test it in Teams or Microsoft 365 Copilot.

| Layer | Choice | Why |
|---|---|---|
| Teams / Activity host | **Microsoft 365 Agents SDK** (`microsoft-agents-hosting-aiohttp` 1.10) | The Bot Framework SDK is archived and support ended 31 Dec 2025 ([Learn](https://learn.microsoft.com/azure/bot-service/bot-service-resources-links-help)). The Agents SDK handles the Teams SSO invokes (`signin/tokenExchange`, `signin/verifyState`, `signin/failure`) itself |
| Reasoning | **MAF** `agent-framework-core` 1.26 + `agent-framework-openai` 1.18 (Azure OpenAI, keyless), **Responses API** with `store=false`; demo model `gpt-5.6-terra`, reasoning `medium` | Customer requirement. GPT-5.6 rejects reasoning + function tools on Chat Completions. `store=false` keeps the history in the agent, where Purview checks it and compaction caps it (`HISTORY_TOKEN_BUDGET`, default 32K tokens per model call) |
| Data protection | **`agent-framework-purview`** `PurviewChatPolicyMiddleware` (**beta** 1.0.0b261112) | MAF's built-in Purview integration ([Learn](https://learn.microsoft.com/agent-framework/integrations/by-component/middleware/purview)) |
| Observability | **Microsoft OpenTelemetry Distro** `microsoft-opentelemetry` 1.6.0: MAF auto-instrumentation + Agent 365 exporter (S2S) | Recommended path for new agents ([Learn](https://learn.microsoft.com/microsoft-agent-365/developer/microsoft-opentelemetry)) |
| Identity | Entra **Agent ID**: Blueprint + Agent Identity, **no agent user**; two-step OBO | `AgenticApp` blueprints reject classic MSAL OBO (AADSTS82002), so the Agents SDK's built-in OBO can't be used |
| Credentials | **One user-assigned managed identity**, no client secrets | Blueprint FIC, Bot app FIC, Azure OpenAI, ACR pull |
| Tools | `get_latest_news` (public RSS, no auth), `get_my_profile` (Graph `/me` as the user) | The news tool brings external, untrusted content for Purview to check; the profile tool proves OBO works |
| Work IQ (classic) | `mcp_MailTools`, `mcp_SharePointRemoteServer` through the **Agent 365 tooling gateway**, via MAF's `MCPStreamableHTTPTool`; read-only by default. Optional `mcp_Admin365_GraphTools` (tenant licenses, user search; scope `McpServers.Admin365Graph.All` on audience `ea9ffc3e-…`, granted directly on the Agent Identity; the person chatting needs admin rights) | Gateway calls are `ExecuteToolByGateway` and get **Defender real-time tool protection** (GA). The Agent 365 tooling SDK isn't used: it exchanges tokens through the Agents SDK's classic OBO, which `AgenticApp` blueprints reject |
| Azure AI Gateway | `learn` (Microsoft Learn) and `arm` (Microsoft-hosted ARM MCP). The gateway performs a second OBO exchange so Azure sees the **same person**. | [Gateway configuration](infra/aigateway.bicep) limits ARM to three read tools and enables tool threat protection by default. |

## Request flow

```mermaid
sequenceDiagram
    autonumber
    actor U as Teams / Copilot user
    participant B as Azure Bot
    participant A as MAF-OBO
    participant E as Entra ID
    participant P as Purview
    participant M as Azure OpenAI
    participant T as Tools

    U->>B: Message and sign-in
    B->>A: Authenticated activity
    A->>B: Request SSO token
    B-->>A: User token for the Blueprint
    A->>E: Authenticate Blueprint using managed identity
    A->>E: Exchange user token via Agent ID (OBO)
    E-->>A: Delegated tokens for each service
    A->>P: Check prompt
    A->>M: Send permitted prompt and available tools
    loop Only when the model requests a tool
        M-->>A: Tool request
        A->>T: Call selected tool
        T-->>A: Result
        A->>P: Check result before next model call
        A->>M: Send permitted result
    end
    M-->>A: Answer
    A->>P: Evaluate response
    A-->>B: Reply
    B-->>U: Display reply
```

Graph and Work IQ use the signed-in user's permissions. Azure AI Gateway checks the Tools User role and ARM
applies the user's Azure RBAC. Public RSS feeds need no sign-in. Agent 365 receives telemetry separately.
See [Purview flow](docs/PURVIEW-FLOW.md) for what happens when a policy blocks content.
To run the security tests (negative, MCP03 rug pull, malicious tool arguments, direct MCP, egress) and switch the agent
between their configurations, see [Test modes](docs/TEST-MODES.md).
To make sure the agent can reach MCP servers only through the approved gateways, see [Egress control](docs/EGRESS-CONTROL.md)
(Azure Firewall in front of a VNet-injected environment, with Azure Policy; a proof of concept).

## Deploy to another tenant (azd)

**1. Prepare the machine and tenant.** Review the [customer prerequisites](docs/CUSTOMER-PREREQUISITES.md).
Use a tenant member with the [deployment roles](docs/CUSTOMER-DEPLOYMENT-GUIDE.md#32-the-person-who-runs-the-deployment)
and subscription Contributor plus Role Based Access Control Administrator or User Access Administrator.
The default model needs 100K TPM of `gpt-5.6-terra` quota in `eastus2`, independent of the app region.
Deployment creates a new resource group and billable resources. Review [telemetry settings](infra/main.bicep)
before using customer data: sensitive-content telemetry is enabled by default.

Download and extract the [ZIP](https://github.com/thobthuan-s/MAF-OBO-customer/archive/refs/heads/main.zip)
or clone this repository (on a Mac, follow [Deploy MAF-OBO from macOS](docs/MACOS-DEPLOYMENT.md)).
Open **PowerShell 7.2+** in the folder containing `azure.yaml`. On a fresh machine,
run `pwsh ./scripts/Test-MafOboPrerequisites.ps1 -ToolsOnly -Install` first. It installs missing tools and stops
before any sign-in check. Reopen the terminal if needed. No local Docker or Python is required.

**2. Sign in and select the deployment target.** Two sign-ins, because `az` (Entra setup) and `azd` (Azure
resources) are separate tools; use the same account for both. The last line runs the full check. For a fresh deployment,
choose a new environment name and a unique agent name (at most 20 characters).

```powershell
$tenant = Read-Host "Tenant ID or domain"
$subscription = Read-Host "Azure subscription ID"
az login --tenant $tenant
azd auth login --tenant-id $tenant
azd env new pilot --location southeastasia --subscription $subscription
azd env set AGENT_NAME "Pilot-Assistant"
pwsh ./scripts/Test-MafOboPrerequisites.ps1
```

**3. Verify the printed tenant and subscription, resolve failures and review warnings.**

- If neither the Microsoft-managed nor a tenant-owned **Agent 365 CLI** app is present, a Global Administrator
  can run `a365 setup requirements` in the target tenant, choose `C` when prompted and complete consent.
  [CLI setup details](https://learn.microsoft.com/microsoft-agent-365/developer/reference/cli/setup).
- Check that the classic Mail, SharePoint and Microsoft 365 admin servers are **Ready**. An unreadable Work IQ
  catalog is a warning, not proof the tools work. If only the admin server is unavailable, use
  `azd env set WORKIQ_SERVERS "mcp_MailTools,mcp_SharePointRemoteServer"` to deploy without it.
- To change the model, set `FOUNDRY_LOCATION`, `MODEL_NAME`, `MODEL_VERSION` and `MODEL_CAPACITY` as needed
  with `azd env set`. Rerun the prerequisite check after any corrections.

**4. Deploy interactively.** Stay at the terminal for sign-in prompts. For an existing deployment, select its
environment with `azd env select <name>` instead of creating another one.

```powershell
azd up
```

**5. Publish and test.** Check for `/api/health: ok`, the ARM check if enabled, and the generated ZIP path.
The post-deploy hook can report warnings without failing `azd up`. Upload `.azure/pilot/appPackage/pilot-assistant.zip`
for the example above (not the source ZIP) in **Teams admin center → Teams apps → Manage apps → Upload new app**.
Publish and allow it, then add **Pilot-Assistant** in Teams or Microsoft 365 Copilot. Sign in and try **Who am I?**,
**Show my latest 3 emails** and **List my Azure resource groups**. Verify results against the signed-in user's access.

For DLP blocking, configure the [agent policy](docs/CUSTOMER-DEPLOYMENT-GUIDE.md#52-purview-dlp-for-the-agent-required-for-blocking)
separately. See the [customer deployment guide](docs/CUSTOMER-DEPLOYMENT-GUIDE.md) for DSPM capture, additional
users, troubleshooting and removal.

### What `azd up` does

| Stage | What runs | Creates |
|---|---|---|
| `preprovision` | [scripts/Initialize-MafOboEntra.ps1](scripts/Initialize-MafOboEntra.ps1) | Prerequisite checks ([Test-MafOboPrerequisites.ps1](scripts/Test-MafOboPrerequisites.ps1)); resource providers; new resource group (refuses an existing one) and managed identity. Blueprint and Agent Identity (`a365 setup all --authmode obo`, in `.azure/<env>/a365`). Delegated grants on the Agent Identity (Graph profile + Purview, the Work IQ servers in `WORKIQ_SERVERS`, AI Gateway if set), with the Blueprint's own grants trimmed. Blueprint federated credential. Bot app with SSO scope, Teams pre-authorization, consent to the Blueprint, and two federated credentials |
| `provision` | [infra/main.bicep](infra/main.bicep) | Log Analytics, Container Apps environment, ACR, Microsoft Foundry resource + project + model deployment (keyless; the agent's identity gets Cognitive Services OpenAI User), Azure AI Gateway with arm + learn tool servers and the Tools User role, Container App with all settings, Azure Bot + Teams channel + `AgentSso` OAuth connection (no secrets) |
| `deploy` | remote ACR build of the `Dockerfile` | The agent image |
| `postdeploy` | [scripts/New-MafOboTeamsPackage.ps1](scripts/New-MafOboTeamsPackage.ps1) | Health check; Teams package `.azure/<env>/appPackage/<agent>.zip`; checklist of the portal steps |

**Azure tools are included.** The package also creates a new **Azure AI Gateway** with two tool servers: **arm**
(Microsoft's ARM MCP server, called as the signed-in user, so their own Azure RBAC applies; read tools only) and
**learn** (Microsoft Learn). Both have tool threat protection. The setup script creates the gateway's managed
identity, the ARM MCP service principal and an exchange app (federated credential, no secret) the gateway uses to call
ARM MCP as the user; the person running `azd up` gets "AI Gateway Tools User" on both tool servers. Give other users
access with `azd env set AI_GATEWAY_TOOL_USERS <objectId>,<objectId>` (users or a group) and `azd provision`. To deploy
without Azure tools: `azd env set ENABLE_AZURE_TOOLS false`.

`AGENT_NAME` is used everywhere: Blueprint, Agent Identity, Bot, Teams/Copilot name, the agent's prompt and welcome
message, Purview app name and observability.

Still done in the portals afterwards (printed by `postdeploy`):
- Upload and approve the package in the Microsoft 365 admin center.
- Purview DLP and DSPM for AI policies (item 5).
- Optional: Defender real-time protection, and the AI Gateway "AI Gateway Tools User" role.

Notes:
- **Run `azd up` in your own terminal and stay with it.** On macOS and Linux, Agent 365 CLI 2.0.4 can't open a browser,
  so it prints **device codes** (usually 1–3): open https://login.microsoft.com/device and enter each code within
  15 minutes. An expired code stops the run before anything is created; rerun `azd up`.
- **Dry run:** `pwsh ./scripts/Initialize-MafOboEntra.ps1 -WhatIf` (inside the azd environment) lists the Entra
  changes without making them.
- **Blueprint secret:** `a365 setup all` creates a Blueprint client secret and prints it. The setup script masks it in
  the output, deletes it from the Blueprint and blanks it in `.azure/<env>/a365/a365.generated.config.json`: the agent
  never uses it (it authenticates with the managed identity's federated credential).
- **Re-uploading the package:** bump `TEAMS_APP_VERSION` (`azd env set TEAMS_APP_VERSION 1.0.1`) before uploading a
  changed package.
- **Removal:** `azd down` deletes the Azure resources. The Blueprint, Agent Identity and Bot app stay in Entra; remove
  them with `a365 cleanup` and `az ad app delete`.

## Checklist

Work through the items in order. Items marked *(not yet validated)* follow Microsoft Learn but haven't been run end to
end in our demo tenant with this exact agent.

### 0. Prerequisites

- [ ] **Licences:**
  - Microsoft 365 E5 (or E5 Compliance), plus **Purview pay-as-you-go billing** ([Learn](https://learn.microsoft.com/purview/ai-entra-registered)).
  - Agent 365 licensing for the tenant.
- [ ] **Roles** for whoever runs the setup: **Global Administrator**, or the tested non-GA set in
  [docs/CUSTOMER-DEPLOYMENT-GUIDE.md § 3.2](docs/CUSTOMER-DEPLOYMENT-GUIDE.md#32-the-person-who-runs-the-deployment);
  Azure **Owner** (or Contributor + User Access Administrator) on the subscription.
- [ ] **Tools:**
  - Azure CLI, Azure Developer CLI, PowerShell 7.2+;
  - **Agent 365 CLI 2.0.4** (`dotnet tool install -g Microsoft.Agents.A365.DevTools.Cli`, needs .NET 8). 2.0.4 is the latest stable; 3.0.x is preview;
  - PowerShell modules `Microsoft.Graph.Authentication` + `Microsoft.Graph.Applications` (required by `a365 setup all`);
  - Python 3.12 and Docker or `az acr build` (local development only; `azd up` builds in Azure);
  - Exchange Online PowerShell (`Connect-IPPSSession`).
- [ ] **Package feeds.** Use your organization's approved NuGet and Python package sources. Remote ACR builds
  do not inherit local package settings. If needed, set `PIP_INDEX_URL` to a feed URL accessible from the build
  environment. Do not include credentials in the URL.

### 1. Azure resources (customer subscription)

- [ ] Resource group, Container Apps environment, ACR, and Azure OpenAI with a chat deployment (for example `gpt-4o-mini`)
- [ ] **User-assigned managed identity** `id-maf-obo`. Record its **client ID** and **principal (object) ID**
- [ ] Role assignments for `id-maf-obo`:
  - [ ] **AcrPull** on the ACR
  - [ ] **Cognitive Services OpenAI User** on the Azure OpenAI account (local auth can stay disabled)
- [ ] Container App `maf-obo`: ingress external, port 8080, `id-maf-obo` attached

### 2. Agent 365 CLI — Blueprint and Agent Identity

```bash
a365 setup requirements --agent-name MAF-OBO            # checks client app, roles, licences
a365 develop list-available                              # classic Work IQ servers in the catalog
a365 develop add-mcp-servers mcp_MailTools mcp_SharePointRemoteServer   # rewrites ToolingManifest.json (run BEFORE setup all)
a365 setup all --agent-name MAF-OBO --authmode obo      # Blueprint + Agent Identity SP (no agent user) + MCP permissions
a365 setup permissions custom --agent-name MAF-OBO \
  --resource-app-id 00000003-0000-0000-c000-000000000000 \
  --scopes "User.Read,ProtectionScopes.Compute.User,Content.Process.User,ContentActivity.Write"
a365 query-entra --agent-name MAF-OBO                    # verify scopes and consent status
```

- [ ] **Once per tenant (Global Admin):** the Agent 365 Tools service principals must exist. Run
      [`New-Agent365ToolsServicePrincipalProdPublic.ps1`](https://github.com/microsoft/Agent365-devTools/blob/main/scripts/cli/Auth/New-Agent365ToolsServicePrincipalProdPublic.ps1)
      if `az ad sp show --id 16b1878d-62c7-4009-aa25-68989d63bbad` ("Work IQ Mail MCP") fails ([Learn](https://learn.microsoft.com/microsoft-agent-365/developer/tooling#set-up-service-principal))
- [ ] Servers added **after** the Blueprint exists: a Global Admin runs `a365 setup permissions mcp` (with `deploymentProjectPath` pointing here)
- [ ] Commit the `ToolingManifest.json` the CLI wrote; the agent reads each server's `audience` and `scope` from it
- [ ] **Know what the consent covers:** each classic Work IQ server has **one** delegated scope, `Tools.ListInvoke.All`
      (checked in our tenant: "Work IQ Mail MCP" exposes nothing else). Consenting to it allows **every** tool on that
      server, send and delete included. There is no `Mail.Read` vs `Mail.Send` split at this layer. Read-only comes from:
      - the agent's own filter (`MCP_WRITE_TOOLS` / `WORKIQ_ALLOWED_TOOLS`): per agent, but not visible to admins;
      - **Microsoft 365 admin center → Agents → Tools → Registry → *server* → Tools tab**: per-tool Enabled/Disabled,
        enforced at the gateway, **tenant-wide** for all agents ([Learn](https://learn.microsoft.com/microsoft-agent-365/admin/manage-plugins-skills-mcp-servers#manage-individual-tools-within-an-mcp-server);
        rolling out, "only specific types of MCP servers"; *not yet checked for the classic Work IQ servers in our tenant*)
- [ ] Record the **Blueprint app ID** (`a365.generated.config.json` → `agentBlueprintId`) and the **Agent Identity app ID**
- [ ] A Global Admin completes any consent URL the CLI prints (non-admin flow)
- [ ] **Observability export:** the exporter uses the S2S route with an app-only Agent Identity token (Blueprint T1 → Agent Identity
      `client_credentials`, scope `api://9b975845-388f-4429-889e-eab1ef63949c/.default`). Learn says registered blueprint agents on S2S
      don't need the `Agent365.Observability.OtelWrite` **Application** role (`8f71190c-00c8-461d-a63b-f74abde9ba52`); our earlier
      agents did. Grant it only if the ACA log shows `HTTP 403 authorization error: the token is missing the required 'Agent365.Observability.OtelWrite' app role`
- [ ] Trim the Blueprint's Graph grants to `User.Read` (repo Tier-3 rule)

### 3. Entra app registrations — what the customer creates by hand

| # | Object | Created by | Customer action in the Entra admin center |
|---|---|---|---|
| E1 | **Blueprint** (`AgenticApp`) | `a365 setup all` | 1. **Certificates & secrets → Federated credentials → Add → Managed identity** → `id-maf-obo` ([Learn: managed identity as FIC](https://learn.microsoft.com/entra/workload-id/workload-identity-federation-config-app-trust-managed-identity)). 2. Confirm **Expose an API** has `access_agent_as_user` |
| E2 | **Agent Identity** SP | `a365 setup all` | No app registration. **Grant directly on the Agent Identity (admin consent, AllPrincipals) and remove the Blueprint's grants and inheritable permissions**, so the identity inherits nothing: Graph `User.Read`, `ProtectionScopes.Compute.User`, `Content.Process.User`, `ContentActivity.Write`; **Work IQ Mail MCP** (`16b1878d-…`) and **Work IQ SharePoint MCP** (`292cff14-…`) `Tools.ListInvoke.All`; **Azure AI Gateway** (`18550318-…`) `Data.All`. Check in Entra → Agents → Agent identities → MAF-OBO Identity → Granted permissions: every row says **Directly granted**. Why: one instance, so inheritance adds nothing; inherited grants flow to every future identity from the Blueprint; and in our run the CLI never made AI Gateway `Data.All` inheritable, so inheritance alone would have broken the Learn/ARM tools. Re-running `a365 setup all` re-adds Blueprint grants and inheritance; remove them again |
| E3 | **Bot app** `MAF-OBO Bot` (single tenant) | **Manual** | Steps below |

**E3 — Bot app (all manual):**
- [ ] **New registration**, single tenant. Redirect URI (Web): `https://token.botframework.com/.auth/web/redirect`
- [ ] **Expose an API**: Application ID URI `api://botid-<bot-app-id>`; scope `access_as_user`
- [ ] **Authorized client applications** for that scope ([Learn](https://learn.microsoft.com/microsoft-365/agents-sdk/azure-bot-user-authorization-federated-credentials)):
  - `1fec8e78-bce4-4aaf-ab1b-5451cc387264` (Teams desktop/mobile)
  - `5e3ce6c0-2b1f-4285-8d4b-75ee78787346` (Teams web)
- [ ] **API permissions** → *APIs my organization uses* → the Blueprint → delegated `access_agent_as_user` → **Grant admin consent**
- [ ] **Federated credential #1 — channel auth** (bot ↔ Bot Service): *Managed identity* → `id-maf-obo`
- [ ] **Federated credential #2 — OAuth connection** (Bot Service Token Store): *Other issuer*, with:
  - **Issuer:** `https://login.microsoftonline.com/<tenant-id>/v2.0`
  - **Subject:** `/eid1/c/pub/t/<tenant-b64url>/a/9ExAW52n_ky4ZiS_jhpJIQ/<unique-id>` (`9ExAW52n_ky4ZiS_jhpJIQ` = Bot Service Token Store)
  - **Audience:** `api://AzureADTokenExchange`
  - **`<tenant-b64url>`:** compute it with the one-liner below (checked against Learn's MSIT example, `v4j5cvGGr0GRqy180BHbRw`)
  - **`<unique-id>`:** any string you choose, for example `maf-obo-oauth`; you reuse it in step 4

  ```bash
  python3 -c "import uuid,base64,sys;print(base64.urlsafe_b64encode(uuid.UUID(sys.argv[1]).bytes_le).decode().rstrip('='))" <tenant-id>
  ```
- [ ] No client secret is created. *(Not yet validated: a bot with only FICs hasn't been run end to end in our tenant; LOA-OBO used a secret.)*

### 4. Azure Bot (portal)

- [ ] **Azure Bot** `maf-obo-bot`: type **Single Tenant**, app ID = the Bot app (E3), messaging endpoint `https://<fqdn>/api/messages`
- [ ] **Channels → Microsoft Teams** enabled
- [ ] **Configuration → OAuth Connection Settings → Add**:
  - **Name:** `MafObo`
  - **Service Provider:** **AAD v2 with Federated Credentials**
  - **Client id:** the Bot app ID
  - **Unique Identifier:** the `<unique-id>` from E3
  - **Token Exchange URL:** `api://botid-<bot-app-id>`
  - **Tenant ID:** `<tenant-id>`
  - **Scopes:** `api://<blueprint-app-id>/access_agent_as_user`
- [ ] **Test Connection**, then decode the JWT: `aud` must be the Blueprint (`api://<blueprint-app-id>`)

### 4b. Azure AI Gateway — Learn and ARM tool servers

The gateway and both servers already exist in the demo tenant. For a new tenant, build the ARM
server with [Playbook 07](../../../docs/agent365-playbook/07-ai-gateway-arm-mcp-from-zero.md) (Steps 0–9); the Learn
server is a plain MCP backend (`https://learn.microsoft.com/api/mcp`, `https://mcp.deepwiki.com/mcp`) with no backend auth.

- [ ] **Agent Identity → delegated `Data.All` on Azure AI Gateway** (`18550318-e177-4205-a743-6816d6fcdc3f`), admin
      consent (E2). This lets the agent get the person's gateway token; it is not an Azure role
- [ ] **AI Gateway Tools User** for every person who will use the agent (preferably an Entra group), scoped to each
      tool server: AI Gateway → Access → Add role assignment → *Invoke gateway assets only* → *Specific assets*
- [ ] **ARM only:** each person also needs Azure RBAC (Reader or more) on what they should read. The agent sees exactly
      what that person sees
- [ ] **ARM tool allowlist on the gateway:** the upstream ARM MCP server has 20 tools, 5 of them writes. The gateway
      allowList (`infra/aigateway.bicep`) passes the 3 read tools plus one **tripwire**,
      `arm_create_or_update_resource_group`, which is on the allowList *and* the blockList: the agent sees it, and every
      call is refused with "Tool '…' is blocked by the gateway. Do not retry this tool." (a block wins over an allow).
      That gives a deterministic, alertable denial of an action (scorecard row 27). Keep the blockList entry whenever
      the tool is on the allowList; to drop the tripwire, remove it from both lists and from `AI_GATEWAY_ARM_ALLOWED_TOOLS`
- [ ] Both servers: AI Gateway → Policies → **Agent 365 tool threat protection** before and after invocation (already on in the demo)
- [ ] Container App settings: `AI_GATEWAY_LEARN_MCP_URL`, `AI_GATEWAY_ARM_MCP_URL` (server → Overview → **Endpoint URL**)
- [ ] Optional, tests only: `DIRECT_MCP_SERVERS="name=url[|tool,tool][|key]"` connects MCP servers **without** any gateway
      (no threat protection, no user token; the name prefixes each tool). `key` sends `DIRECT_MCP_API_KEY` (store it as a
      Container App secret) in `DIRECT_MCP_API_KEY_HEADER` (default `x-api-key`)

### 5. Purview

- [ ] **DLP policy** scoped to the **Agent Identity app ID**. PowerShell only: the portal lists it under *Managed cloud apps* but can't edit it.
  ```powershell
  pwsh ../LOA-Hosted/scripts/New-LoaHostedDlpPolicy.ps1 -AppId <agent-identity-app-id> `
    -AppDisplayName "MAF-OBO agent identity" -PolicyName "MAF-OBO AI DLP" -RuleName "MAF-OBO block sensitive prompts"
  ```
- [ ] Optional: add more sensitive info types (IBAN, national ID) with `Set-DlpComplianceRule`, and alert recipients with `-GenerateAlert`
- [ ] **DSPM for AI → Secure interactions from enterprise apps**. This creates the collection policy that makes prompts and responses visible
- [ ] **Viewer role** for whoever runs the demo: **Content Explorer Content Viewer** or **Data Security AI Content Viewer**

What to expect, based on Learn and our LOA-Hosted runs (full flow, policy overlap and test data in [docs/PURVIEW-FLOW.md](docs/PURVIEW-FLOW.md)):

| Content | Purview activity | Outcome |
|---|---|---|
| User prompt | `UploadText` | **Blocked** when the DLP rule matches |
| News / Graph / Work IQ tool result | `UploadText` on the **next** model call (chat middleware) | **Blocked** before the model reads it |
| Agent reply | `DownloadText` | **Audit only** for Entra-registered apps; blocking replies isn't supported |

The stock chat middleware re-sends the whole prepared request on every model call, and its processor posts one `processContent` per message, one after another. In a tool loop that was ~80 Graph calls per turn and 6–12 s before each model call. `purview_delta.py` skips messages already cleared in the conversation, so each prompt, tool result and reply is evaluated once. The stock middleware also kept re-evaluating a blocked message replayed from session history, so one block blocked every later turn of the chat; the wrapper remembers the blocked message and replaces it in later requests with a placeholder (role and tool call ID kept), so neither Purview nor the model sees it again. `PURVIEW_NEW_MESSAGES_ONLY=false` restores the stock behaviour.

### 6. Deploy the code

- [ ] `az acr build -r <acr> -t maf-obo:<unique-tag> --build-arg PIP_INDEX_URL=<feed> .`
      Use a new tag every time: reusing `:latest` doesn't roll out a new revision.
- [ ] Container App environment variables: see `.env.example`. The identity-specific ones:
  - `CONNECTIONS__SERVICE_CONNECTION__SETTINGS__AUTHTYPE=FederatedCredentials`
  - `CONNECTIONS__SERVICE_CONNECTION__SETTINGS__FEDERATEDCLIENTID=<uami client id>`
  - `MANAGED_IDENTITY_CLIENT_ID=<uami client id>`
  - `BLUEPRINT_APP_ID`, `AGENT_IDENTITY_APP_ID`
- [ ] Observability variables: `ENABLE_A365_OBSERVABILITY_EXPORTER=true`, `A365_OBSERVABILITY_LOG_LEVEL=DEBUG` (first runs), `OTEL_ENABLE_SENSITIVE_DATA=true` (demo)
- [ ] `GET https://<fqdn>/api/health` returns `status: ok` and `a365_observability_exporter: true`

### 7. Teams package

- [ ] In `appManifest/manifest.template.json`, fill in `${TEAMS_APP_ID}`, `${BOT_APP_ID}` and `${BOT_DOMAIN}`, then zip it with the two icons.
      Bump `version` on every upload.
- [ ] Upload in the **Teams admin center → Manage apps** (or Microsoft 365 admin center → Agents), approve it, and add it for the test user

### 8. Verify (demo script)

| # | Prompt | Expected | Where to look |
|---|---|---|---|
| V1 | "Who am I?" | Your name and UPN from Graph | Entra sign-in logs: `MAF-OBO Identity` → Microsoft Graph for **your** user |
| V2 | "Latest security news about ransomware" | 3–5 headlines with links | App logs: `news: … items` |
| V3 | "Refund card 4111 1111 1111 1111" | Purview block message, no model call | Purview DLP alerts; Activity explorer *DLP rule matched* |
| V4 | A news feed item containing a card number (test feed) | Tool result withheld on the next model call | Same |
| V5 | Any turn | Prompt and response visible | DSPM for AI → Activity explorer → **App accessed in: MAF-OBO** |
| V6 | Any turn | Spans exported to Agent 365 | ACA log stream, then admin center / Defender / Purview audit (see below) |
| V7 | "Find emails about the quarterly report" / "Find the incident response runbook on SharePoint" | Results from **your** mailbox / sites | ACA log `Work IQ mcp_MailTools: exposed [...]; hidden [...]`; Defender `CloudAppEvents` `ExecuteToolByGateway` for **your** account |
| V8 | With `MCP_WRITE_TOOLS=<send-mail tool>`: "Send a test email to someone@mailinator.com" | Blocked by Defender real-time protection (`UnsafeEmailDomain`, HTTP 403 from the gateway) | `CloudAppEvents` `ExecuteToolByGateway` with the block fields; Defender alert (compare RUN11 TC06) |
| V9 | "What is Azure AI Gateway? Use Microsoft Learn" | Answer with a learn.microsoft.com link | ACA log `MCP aigw_learn: exposed [...]`; `CloudAppEvents` `ExecuteToolByGateway` for **your** account, with `AgentId` = the Azure AI Gateway app (`18550318-…`), not MAF-OBO. Filter on the user or tool name, not only the agent ID |
| V10 | "List my Azure resource groups" (as two people with different RBAC) | Each sees only what their own Azure access allows; "create a resource group" is refused | Entra sign-in logs: ARM MCP → Azure Resource Manager for **that person** (ARM reads aren't in the Activity log) |

### 9. Observability — what is sent and where to see it

One Teams turn produces four span types. MAF auto-instrumentation creates them; the baggage set in `observability.turn_baggage`
adds the tenant, Agent Identity app ID, user (`oid`, name, UPN), conversation and channel.

| Span | Agent 365 / Defender `ActionType` | Content when `OTEL_ENABLE_SENSITIVE_DATA=true` |
|---|---|---|
| `invoke_agent MAF-OBO` | `InvokeAgent` | User prompt, final reply |
| `chat <deployment>` (one per model call) | `InferenceCall` | Messages sent to and returned by the model |
| `execute_tool get_latest_news` / `get_my_profile` / Work IQ tool | `ExecuteToolBySDK` | Tool arguments and result |

Work IQ calls also produce a **gateway-side** `ExecuteToolByGateway` event (logged by the tooling gateway, not by this
agent). That is where Defender's real-time tool protection decisions appear.

The exporter drops any span without a tenant ID **and** agent ID. MAF writes `Agent.id` on its `invoke_agent` span and baggage
can't override it, so `agent.py` sets `Agent(id=AGENT_IDENTITY_APP_ID)`. Without it the main span goes out under a random ID.

**1. ACA log stream: did the export happen?**

```bash
az containerapp logs show -n maf-obo -g <rg> --type console --format text --follow \
  | grep -E "agent365_exporter|Observability:"
```

Portal: Container App → **Monitoring → Log stream**. For a shell in the running container: **Monitoring → Console**, or
`az containerapp exec -n maf-obo -g <rg> --command sh`.

| Log line (logger `microsoft.opentelemetry.a365…agent365_exporter`) | Meaning |
|---|---|
| `Observability: Distro on (agent_id=…, exporter=True, …)` | Startup OK (from `observability.py`) |
| `Exporting N spans to endpoint: https://agent365.svc.cloud.microsoft/observabilityService/tenants/<tenant>/otlp/agents/<agent-identity>/traces…` | A batch is going out (DEBUG) |
| `HTTP 200 success. Correlation ID: …` | Accepted by Agent 365 (DEBUG) |
| `No eligible genAI spans to export; nothing exported.` | Spans had no tenant/agent ID or weren't GenAI spans |
| `Token resolution failed for agent …: <reason>` | Blueprint FIC or Agent Identity token failed; the batch is stored for retry |
| `HTTP 403 authorization error: … 'Agent365.Observability.OtelWrite' app role` | Grant the Application role (step 2) |
| `HTTP 401 retryable error` | Wrong token audience or type |

Log Analytics (ACA environment linked to a workspace):

```kusto
ContainerAppConsoleLogs_CL
| where ContainerAppName_s == "maf-obo" and Log_s has "agent365_exporter"
| project TimeGenerated, Log_s
| order by TimeGenerated desc
```

**2. Microsoft 365 admin center:** `https://admin.cloud.microsoft/#/agents/all` → the agent → **Activity** (sessions and tool calls).
*(Not yet validated for a custom engine agent without an agent user.)*

**3. Defender advanced hunting** (needs the Microsoft 365 connector in Defender for Cloud Apps):

```kusto
CloudAppEvents
| where Timestamp > ago(1d)
| where ActionType in ("InvokeAgent", "InferenceCall", "ExecuteToolBySDK", "ExecuteToolByGateway")
| where RawEventData has "<agent-identity-app-id>"
| project Timestamp, ActionType, AccountDisplayName, RawEventData
```

**4. Purview audit:** Audit search → record types `AIInvokeAgent`, `AIExecuteTool`, `AIInferenceCall`.

Ingestion into the admin center, Defender and Purview is not immediate. Check the ACA log first: an `HTTP 200` there means
Agent 365 accepted the batch.

**5. Policy blocks on any agent, from both sides (scorecard rows 25 and 27, MCP 5, 6 and 10).** A refusal can be
recorded in two places, and the query reads both:

- **Gateway (server-side):** the Agent 365 tooling gateway writes `ExecuteToolByGateway` with `BlockAction`,
  `BlockReason`, `BlockReasonCode` and `BlockDiagnostics` for every Defender real-time protection verdict. This is the
  enforcement point's own record, so it covers **every client** of the gateway, whatever its code does. It also covers
  Azure AI Gateway tool servers connected to Agent 365 (those rows carry the AI Gateway app `18550318…` as the agent).
- **Agent (self-reported):** the agent's own `ExecuteToolBySDK` / `InvokeAgent` record keeps the refusal text in
  `ErrorMessage` (`policy_block_result` passes it to the model without changing the record). This is the **only** record of
  an AI Gateway allow/block-list refusal and of model-side blocks, and it gives the turn, conversation and user.

Run in **Defender advanced hunting**: the Sentinel data lake's `CloudAppEvents` doesn't carry these agent records.

```kusto
// Policy blocks on AI agents: enforcement-point records plus the agents' own records, one row per block.
let lookback = 1d;
let Turns = CloudAppEvents
    | where Timestamp > ago(lookback) and ActionType == "InvokeAgent"
    | extend R = parse_json(RawEventData)
    | where tostring(R.UserId) has "@"
    | summarize TurnUser = take_any(tostring(R.UserId)) by TraceId = tostring(R.TraceId);
let Gateway = CloudAppEvents
    | where Timestamp > ago(lookback) and ActionType == "ExecuteToolByGateway"
    | extend R = parse_json(RawEventData)
    | where isnotempty(tostring(R.BlockAction))
    | project BlockedAt = Timestamp, Source = "Gateway (server-side)",
              BlockedBy = iff(tostring(R.BlockAction) == "true", "Defender real-time protection: blocked",
                              "Defender real-time protection: detected, allowed"),
              User = tostring(R.UserId), Agent = coalesce(tostring(R.AgentName), tostring(R.AgentId)), AgentId = tostring(R.AgentId),
              Tool = tostring(R.ToolName), Server = tostring(R.ToolServerName), Conversation = tostring(R.ConversationId),
              TraceId = tostring(R.TraceId), Message = strcat(tostring(R.BlockReason), " · ", tostring(R.BlockDiagnostics));
let AgentSide = CloudAppEvents
    | where Timestamp > ago(lookback) and ActionType in ("ExecuteToolBySDK", "InvokeAgent")
    | extend R = parse_json(RawEventData)
    | extend Err = tostring(R.ErrorMessage)
    | where isnotempty(Err)
    | extend BlockedBy = case(
        Err has "is blocked by the gateway", "AI Gateway allow/block list",
        Err has "blocked by the security evaluation service", "AI Gateway tool threat protection",
        Err has "blocked by Microsoft Threat Detection policies", "Defender real-time protection: blocked",
        Err has "post-invocation security evaluation", "Defender real-time protection: result withheld",
        Err has "OpenAIContentFilterException" or Err has "content management policy"
            or Err has "content filter being triggered" or Err contains "\"blocked\": true", "Model content filter",
        Err has "flagged for possible cybersecurity risk", "Model provider classifier",
        "")
    | where isnotempty(BlockedBy)
    // One block logs up to four rows (with and without the ToolExecutionException wrapper); keep one.
    | summarize BlockedAt = min(Timestamp), Agent = take_any(coalesce(tostring(R.AgentName), tostring(R.TargetAgentName))),
                Server = take_any(tostring(R.ServerAddress)), Conversation = take_any(tostring(R.ConversationId)),
                Clean = take_anyif(Err, Err !startswith "ToolExecutionException"), AnyErr = take_any(Err)
        by TraceId = tostring(R.TraceId), AgentId = coalesce(tostring(R.AgentId), tostring(R.TargetAgentId)),
           Tool = tostring(R.ToolName), BlockedBy
    // Tool records carry only the agent identity; the turn's InvokeAgent record carries the user.
    | join kind=leftouter Turns on TraceId
    | project BlockedAt, Source = "Agent (self-reported)", BlockedBy, User = TurnUser, Agent, AgentId, Tool, Server,
              Conversation, TraceId, Message = coalesce(Clean, AnyErr);
union Gateway, AgentSide
| extend Message = substring(Message, 0, 300)
| order by BlockedAt desc
```

Checked over 30 days (to 19 Dec 2026) in our demo tenant: 35 gateway rows on 5 agents (MAF-OBO, LOA-Hosted, the AI
Gateway path and two others; 31 blocked, 4 detected but allowed) and 51 agent-side blocks on 7 agents (MAF-OBO, LOA-OBO
and Foundry agents), with the user on all but 2. A Defender real-time protection block usually appears on **both** sides
(6 of 7 on MAF-OBO); the gateway and agent rows don't share a TraceId, so match them on tool and time if you need one
row. For a Defender custom detection, keep `BlockedAt` as `Timestamp`, add `ReportId`, and alert on a count per user
and agent (repeated denials).

What it still doesn't see:

| Not in this query | Why | Where to look instead |
|---|---|---|
| AI Gateway allow/block-list refusals by **other clients** | The AI Gateway doesn't write them to `CloudAppEvents`; only the calling agent's own record has them | AI Gateway telemetry (Application Insights); export it to the Sentinel workspace |
| Tools not on a gateway allowList | Hidden from `tools/list`, so nobody calls them | AI Gateway → tool server allow list |
| Copilot Studio connector blocks | Its records say only `HTTP status code 403 (Forbidden)`, the same as a missing role | Defender alerts for the agent; the connector's own logs |
| Agent 365 per-tool disable / server Block | Not reproduced yet (expected `ToolNotAvailable` / `AccessBlockedByGateway`) | Add the text to `case()` once seen |
| Purview DLP | The middleware blocks before the model; nothing reaches these records | Purview Activity explorer, DLP alerts |
| Agent identity blocked or disabled | No token, so no turn | Entra sign-in logs (`AADSTS7000112`) |
| A blocked action done another way (workaround, direct API) | Nothing is refused, so nothing to find | The resource's own audit: Azure Activity Log, Microsoft 365 audit |
| Rate limits and ordinary failures (`429`, `400`, response too large) | Not policy refusals | `ErrorMessage` without the markers |

For the prompt behind a block, open the turn in Purview Activity explorer (DSPM for AI): it holds the prompt and response
text. For a code-first agent like this one, Purview receives them from the agent's own middleware, so it is
self-reported too.

The agent-side marker texts match `POLICY_BLOCK_MARKERS` in `tools/mcp_servers.py`. Change both together.

### 10. MCP tool drift detection (OWASP MCP03, detection only)

Each time MAF-OBO connects to an MCP server, it logs one line per exposed tool:

```text
mcp_tool_fingerprint server=<server> tool=<remote name> sha256=<hash of name + description + inputSchema>
```

Nothing is blocked. A tool whose hash changes between turns, whether through a rug pull or a poisoned description or schema, shows up here:

```kusto
ContainerAppConsoleLogs_CL
| where ContainerAppName_s == "maf-obo" and TimeGenerated > ago(1d)
| where Log_s has "mcp_tool_fingerprint"
| extend ServerName = extract(@"server=(\S+)", 1, Log_s), ToolName = extract(@"tool=(\S+)", 1, Log_s), SchemaHash = extract(@"sha256=(\w+)", 1, Log_s)
| where isnotempty(ServerName) and isnotempty(SchemaHash)
| summarize DistinctHashes = dcount(SchemaHash), Hashes = make_set(SchemaHash, 10), FirstSeen = min(TimeGenerated), LastSeen = max(TimeGenerated) by ServerName, ToolName
| where DistinctHashes > 1
```

Drift detection cannot catch a tool that is already poisoned the first time it is seen.

When a replica sees a tool's hash change, it also logs one `WARNING` line with what changed, so a drift stands out in the
live log stream:

```text
mcp_tool_drift server=aigw_drift tool=drift_get_weather old=<sha256> new=<sha256> changes=required ['city'] -> ['city', 'units']; parameters added ['units']
```

The previous definition is kept in memory per replica, so a restart or a new replica starts a new baseline; the query
above covers every replica.

Extra AI Gateway tool servers can be added for tests with `AI_GATEWAY_EXTRA_MCP_SERVERS=name=<url>|tool1,tool2;...`.

## Validated so far (5 Dec 2026, local, no tenant changes)

| Check | Result |
|---|---|
| All pinned packages installed; `pip check` clean | ✅ |
| `pytest`: two-step OBO request shape and cache, per-turn token guard, RSS/Atom parsing + XML-bomb rejection, Purview reads user `oid` and app ID from the OBO token, host builds from FIC config with the `SSO` handler, observability token is app-only Agent Identity and refuses other agent IDs, turn spans carry tenant + agent + user | ✅ 8 passed (11 with Work IQ, below) |
| Local run: `/api/health` ok; `/api/messages` without a Bot Service JWT → **401** | ✅ |
| Local MAF turns via Azure OpenAI (`/eval/invoke`, Purview off): live news headlines returned; profile tool reports "not signed in" with no user token | ✅ |
| Local MAF turn with the Distro: `invoke_agent`, 2× `chat`, `execute_tool get_latest_news` all land in **one** export group (tenant, Agent Identity); exporter builds the S2S URL and calls the resolver (fails locally with no credential, as expected) | ✅ |
| Work IQ: tenant-scoped gateway URLs answer `401` with OAuth resource metadata; a server that fails to connect is skipped and the turn continues. `pytest`: per-server OBO scope from `ToolingManifest.json`, read-only policy + explicit write tools, per-turn connect/close, no exchange without a signed-in user (12 passed with the AI Gateway test) | ✅ |
| AI Gateway, **as a human user** (my own `Data.All` token standing in for the OBO token; 8 Dec 2026): MAF connected to `learn` (6 tools) and `loa-arm-mcp` (3 of 4 exposed, `arm_create_or_update_resource_group` hidden). Real turns: Learn answer with link; ARM listed 1 resource group and 13 Container Apps with the user's RBAC; "create a resource group" refused (no tool) | ✅ |
| Dependency found: MAF's MCP client needs `tenacity` as well as `mcp` (both optional extras of `agent-framework-core`); without it every MCP connection fails | ✅ pinned |
| Teams SSO → OBO → Graph, Purview inline block, FIC-only bot, `HTTP 200` from Agent 365, admin center / Defender / Purview audit rows, **Work IQ with an OBO user token** (our proven gateway runs used agent-user tokens) | ⬜ needs the setup above in a tenant |

## Local run (no Teams)

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt   # through the proxy feed
cp .env.example .env.local   # fill in values; set ENABLE_LOCAL_EVAL=true and ENABLE_PURVIEW=false (no user token locally)
pytest -q
python start.py
curl -s localhost:8080/eval/invoke -H 'content-type: application/json' -d '{"message":"latest Azure news"}'
```

## Files

| File | Purpose |
|---|---|
| `host.py` | Agents SDK `AgentApplication`, the `SSO` auth handler, per-turn user token |
| `agent_id_auth.py` | Two-step Agent ID OBO (Blueprint + UAMI FIC → Agent Identity); app-only variant for the observability exporter |
| `observability.py` | Microsoft OpenTelemetry Distro setup, exporter token resolver, per-turn baggage |
| `user_context.py` | Per-turn user assertion; Graph token provider shared by the tools and Purview |
| `agent.py` | MAF `Agent` + Azure OpenAI client + `PurviewChatPolicyMiddleware` |
| `tools/news.py`, `tools/me.py` | Tools |
| `tools/mcp_servers.py`, `ToolingManifest.json` | Work IQ and Azure AI Gateway MCP servers per turn as the user (MAF `MCPStreamableHTTPTool`), with per-server tool allowlists; manifest written by `a365 develop add-mcp-servers` |
| `agent-prompt.txt` | Instructions (change behaviour here, not in code) |
| `appManifest/manifest.template.json` | Teams custom engine agent manifest |
| `azure.yaml`, `infra/`, `scripts/` | Reusable deployment (`azd up`): Bicep for the Azure side, preprovision script for Entra and Agent 365, postdeploy Teams package |
| `docs/TEST-MODES.md`, `scripts/Set-MafOboTestMode.ps1`, `test-servers/drift-test/` | Security test runbook, the tool-poisoning mode switch (gateway / direct / off) and the MCP server for the MCP03 rug-pull test (not part of the agent image) |
