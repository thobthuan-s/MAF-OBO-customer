# MAF-OBO — Customer deployment guide

One page for whoever deploys the agent in their own tenant. It covers what you receive, what you need, how to deploy,
what is still manual, how to test, and how to run and remove it. Every step here was run end to end in a fresh demo
tenant on 14 December 2026.

## 1. What the agent is

A Microsoft Agent Framework agent (Python) that works in **Microsoft Teams and Microsoft 365 Copilot** and acts
**as the signed-in user**, through Entra Agent ID on-behalf-of. It never uses its own access to read user data.

| It can | Through | Access |
|---|---|---|
| Read your mail and summarise it | Work IQ Mail (Agent 365 tooling gateway, Microsoft-hosted) | Your mailbox only |
| Find SharePoint / OneDrive files and their labels | Work IQ SharePoint | Files you can open |
| Answer Microsoft 365 admin questions (read-only) | Work IQ Microsoft 365 admin | Your admin roles |
| List and query your Azure resources (read-only) | ARM MCP through a new **Azure AI Gateway** | Your Azure RBAC |
| Answer from Microsoft Learn | Microsoft Learn MCP through the same gateway | Public |
| Profile and security news | Microsoft Graph, RSS | — |

Built-in controls: Microsoft Purview checks every prompt, tool result and reply (DLP enforcement needs a policy, see
5.2), and Agent 365 observability sends traces to Defender and Purview. The gateway applies tool threat protection and
a rate limit to Azure tools. Only read tools are loaded, with one exception: creating a small text file in SharePoint
or OneDrive (`createSmallTextFile`), which is on by default and runs only after the user approves a card showing the
exact file name, location and content. Every other write tool stays hidden unless an admin explicitly allows it
(`MCP_WRITE_TOOLS`). No secrets are stored anywhere: every service-to-service trust uses managed identities and
federated credentials.

## 2. What you receive

The `MAF-OBO` folder, which contains:

| Path | Purpose |
|---|---|
| `azure.yaml`, `infra/` | Azure Developer CLI template. Bicep creates the Azure resources |
| `scripts/Test-MafOboPrerequisites.ps1` | Preflight: every prerequisite as PASS / WARN / FAIL; offers to install missing local tools |
| `scripts/Initialize-MafOboEntra.ps1` | Entra and Agent 365 setup. `azd up` runs it automatically; supports `-WhatIf` |
| `scripts/New-MafOboTeamsPackage.ps1` | After deployment: health check, Azure-tools check, Teams/Copilot app package |
| `*.py`, `tools/`, `agent-prompt.txt`, `Dockerfile` | The agent (built into a container in your Azure registry) |
| `scripts/New-MafOboDlpPolicy.ps1` | Purview DLP policy for the agent (section 5.2) |
| `README.md`, `docs/PURVIEW-FLOW.md` | Reference |

Don't use any file that names another tenant (`a365.config.json`, `a365.generated.config.json`,
`appManifest/maf-obo.zip`, `appManifest/manifest.json`, `.env`, `.azure/`, the logs and screenshots in `docs/`). The handover zip
excludes them; see section 10.

## 3. Prerequisites

Each item says **what it is** and **why it's needed**. The preflight
`pwsh ./scripts/Test-MafOboPrerequisites.ps1` checks the tools, your account and roles, licences, the Agent 365 CLI
app, Work IQ, the region, model quota, the resource group and providers (PASS / WARN / FAIL). Confirm the **Purview**
items, **Entra ID P1/P2** and **Frontier enrolment** yourself.

### 3.1 On the deployment machine (macOS, Windows or Linux)

- **Azure CLI** (`az`): Microsoft's command line for Azure. The scripts use it to sign in, create Entra apps and
  permissions, and read the tenant.
- **Azure Developer CLI** (`azd`): runs the whole deployment (`azd up`): creates the Azure resources from the Bicep
  files, builds the container in your Azure registry and deploys it. No Docker needed on your machine.
- **PowerShell 7.2 or later** (`pwsh`): runs the setup scripts in `scripts/` on any OS.
- **.NET SDK 8**: installs the next item and runs it (the Agent 365 CLI is a .NET 8 tool).
- **Agent 365 CLI 2.0.4** (`dotnet tool install -g Microsoft.Agents.A365.DevTools.Cli --version 2.0.4`): Microsoft's
  tool that registers the agent with Agent 365 (creates the agent's Blueprint, Agent Identity and registration). Version
  2.0.4 is the one tested; newer previews behave differently.
- **PowerShell modules `Microsoft.Graph.Authentication` and `Microsoft.Graph.Applications`**: the Agent 365 CLI
  refuses to start setup without them. It tries to install them itself, which fails if PowerShell Gallery is blocked.
  Install once: `pwsh -c "Install-Module Microsoft.Graph.Authentication, Microsoft.Graph.Applications -Scope CurrentUser"`.
- **PowerShell module `ExchangeOnlineManagement`**: only for the Purview DLP script after deployment (section 5.2):
  `pwsh -c "Install-Module ExchangeOnlineManagement -Scope CurrentUser"`.
- **A browser on the same machine**: for the sign-in device codes (and, as Global Administrator, one admin-consent
  page) during `azd up`.

You don't have to install these by hand. The preflight (`Test-MafOboPrerequisites.ps1`) lists anything missing with its
install command and asks **"Install … now? [Y/n]"** (`-Install` skips the question). On a fresh machine run it with
`-ToolsOnly` first: it checks and installs the tools and stops before the sign-in checks. It never needs admin rights except
where the OS package manager does:

| Missing | Windows | macOS | Linux |
|---|---|---|---|
| Azure CLI | `winget install -e --id Microsoft.AzureCLI` | `brew install azure-cli` | prints the [install page](https://learn.microsoft.com/cli/azure/install-azure-cli) |
| Azure Developer CLI | `winget install -e --id Microsoft.Azd` | `brew tap azure/azd && brew install azd` | `curl -fsSL https://aka.ms/install-azd.sh \| bash` |
| .NET 8 (also when only a newer .NET is installed) | `winget install -e --id Microsoft.DotNet.SDK.8` | Microsoft's `dotnet-install.sh --channel 8.0` into `~/.dotnet` (no admin) | same as macOS |
| Agent 365 CLI | `dotnet tool install -g Microsoft.Agents.A365.DevTools.Cli --version 2.0.4` | same | same |
| PowerShell modules | `Install-Module <name> -Scope CurrentUser`, from whatever PowerShell repository the machine has registered | same | same |

Answer **n** and it installs nothing: it prints the commands and fails the check. It can't install PowerShell 7 itself
(it runs in it) or a missing package manager (winget / Homebrew); then it shows the install page instead. If .NET 8 was
installed into `~/.dotnet`, add the `export DOTNET_ROOT=… PATH=…` line it prints to your shell profile.

### 3.2 The person who runs the deployment

- **A member account in the tenant** (not a guest): Agent 365 and Entra Agent ID refuse some operations for guest
  accounts.
- **Global Administrator** (simplest), or this set of narrower roles, **tested end to end without Global Admin**
  (`azd up`, Teams publish, agent answering in Copilot; every Entra change made by the non-GA account):

  | Role | Why |
  |---|---|
  | **Agent ID Developer** | `a365 setup all`: creates the Blueprint, Agent Identity and inheritable permissions |
  | **Cloud Application Administrator** | Creates the Bot and exchange apps and their service principals, and grants tenant-wide delegated consent on the Agent Identity, Bot app and exchange app (no Microsoft Graph *application* permissions are used, so Privileged Role Administrator isn't needed) |
  | **Agent Registry Administrator** | Registers the agent in Agent 365 (was part of the tested set; not tested without it) |
  | **Teams Administrator** | Uploads and publishes the app package (section 5.1) |
  | **Compliance Administrator** | Purview DLP policy (section 5.2) and DSPM collection policy (section 5.3) |

  Without Global Admin the Agent 365 CLI ends its step with **"Blueprint Permission Grants PENDING"**, a consent URL to
  "forward to Global Administrator" and **"Missing service principal mcp_CalendarTools"**. Ignore all three: the setup
  removes those Blueprint permissions and grants what the agent needs on the Agent Identity instead.
- **Owner on the Azure subscription** (or Contributor + User Access Administrator): needed to create the resource
  group and to give the agent's managed identity its roles (pull from the registry, call the model).
- **Purview roles to *read* the evidence afterwards**. Global Administrator alone was not enough in testing:
  - **Audit Reader**: audit log search and the DLP / DSPM Activity explorer.
  - **Data Security AI Content Viewers**: read the captured prompt and response text.
  - **eDiscovery Manager**: search the captured prompts and responses in eDiscovery.

### 3.3 Tenant (Microsoft 365 / Entra)

- **Agent 365 licensing** (for example Microsoft 365 E7, or an Agent 365 / Agent Frontier SKU) and **Frontier
  programme** enrolment: Agent 365 features (Agent ID, the Work IQ tools, agent observability) only work in licensed,
  enrolled tenants.
- **Agent 365 CLI enterprise app** (Microsoft-managed): lets the Agent 365 CLI sign in to your tenant. The preflight
  runs `CI=true a365 setup requirements` to confirm it; no custom app registration is needed.
- **Work IQ MCP servers Ready** (Mail, SharePoint, Microsoft 365 admin): the Microsoft-hosted tools the agent uses to
  read mail, files and admin data as the user. The preflight checks they are listed as Ready in your tenant.
- **Microsoft Entra ID P1 or P2** (included in Microsoft 365 E3/E5/E7): Conditional Access applies to the agent's
  sign-ins as the user, and the sign-in logs show the agent's identity type.
- **Microsoft Purview pay-as-you-go billing** (Purview portal → Settings → Account details), linked to an Azure
  subscription: required for DLP on Entra-registered AI apps like this agent, and for the DSPM collection policies that
  store prompts and responses.
- **Purview E5 (or equivalent) per-user licences** (included in Microsoft 365 E5/E7): needed for collection policies.

### 3.4 Each person who will use the agent

- **Microsoft Teams** and **Microsoft 365 Copilot** licences: the agent appears in Teams and in the Microsoft 365
  Copilot app.
- **Exchange Online mailbox** and **SharePoint / OneDrive**: the agent only reads what the user already has.
- **For the Azure tools only**: the **AI Gateway Tools User** role on the gateway's tool servers (the deployer gets it
  automatically; add others with `AI_GATEWAY_TOOL_USERS`), plus normal Azure RBAC (for example Reader) on whatever they
  should see.

### 3.5 Azure subscription

- **A region that offers Azure AI Gateway** (for example `southeastasia`, `eastus2`, `swedencentral`): the agent's
  Azure and Learn tools go through it.
- **Model quota**: `gpt-5.6-terra`, GlobalStandard, 100K tokens per minute, in `eastus2` by default (change with
  `FOUNDRY_LOCATION`, `MODEL_NAME`, `MODEL_CAPACITY`). The preflight checks available quota.
- **A new resource group name**: the setup creates the group and refuses one it didn't create, because removal
  (`azd down`) deletes the whole group.
- **Resource providers**: Microsoft.App, BotService, ContainerRegistry, CognitiveServices, ApiManagement,
  OperationalInsights and ManagedIdentity. The setup registers any that are missing (needs Owner or Contributor).

### 3.6 What you do NOT need

- An existing Azure OpenAI or Foundry resource, Bot, gateway or app registration: everything is created new.
- Docker, Python or Node.js on the deployment machine: the container is built in Azure.
- Client secrets or certificates: all trust uses managed identities and federated credentials.

## 4. Deploy (about 15 minutes, one sitting)

Run this **in your own terminal and stay with it**. On macOS and Linux the Agent 365 CLI can't open a browser, so it
prints **device codes** (1–3). Enter each at https://login.microsoft.com/device within 15 minutes, sign in with the
deployer account, and on **"Approve sign-in on another device"** click **Approve** ("This wasn't me" cancels the run).
An expired or cancelled code stops the run before anything is created; just run `azd up` again.

```bash
cd MAF-OBO
pwsh ./scripts/Test-MafOboPrerequisites.ps1 -ToolsOnly   # 1. tools only, no sign-in yet; offers to install what's missing
az login --tenant <tenant-id>                            # 2. two sign-ins, same account: az (Entra setup script) ...
azd auth login --tenant-id <tenant-id>                   #    ... and azd (Azure resources)
azd env new <name> --location <region> --subscription <subscription-id>   # 3. settings
az account show --query '{tenant:tenantId,subscription:name}' -o table   #    check the tenant and subscription
azd env set AGENT_NAME "<Agent-Name>"          # ≤ 20 characters, unique in the tenant
# optional: azd env set AI_GATEWAY_TOOL_USERS <user-or-group-objectId>,...   (Azure tools for more people)
# optional: azd env set ENABLE_AZURE_TOOLS false                              (no AI Gateway)
# optional: azd env set ENABLE_TOOL_THREAT_PROTECTION false                   (no Defender/Purview licence for it)
# optional: azd env set MCP_APPROVAL_TOOLS none                               (no approval-gated file creation)
# optional: azd env set FOUNDRY_LOCATION eastus2 MODEL_NAME gpt-5.6-terra ...
pwsh ./scripts/Test-MafOboPrerequisites.ps1    # 4. full check: roles, licences, quota; fix every FAIL
pwsh ./scripts/Initialize-MafOboEntra.ps1 -WhatIf   # optional dry run of the Entra changes
azd up                                          # 5. deploy (1–3 more device-code sign-ins for the Agent 365 CLI)
```

As Global Administrator you may see **one admin-consent page** in the browser for the Blueprint: sign in and
**Accept**. If the page then says "Try that again using a different browser", consent has still been recorded; the run
continues. Without Global Admin there is no page; the CLI prints "PENDING" and a consent URL instead, which you can
ignore (section 3.2).

### What `azd up` creates

| Where | Created |
|---|---|
| Entra / Agent 365 | Blueprint, Agent Identity and Agent 365 registration (named after `AGENT_NAME` by the Agent 365 CLI), Bot app `<Agent> Bot` (Teams sign-in), exchange app `<Agent> ARM exchange`; service principals for Work IQ Mail/SharePoint, ARM MCP and Azure AI Gateway if missing |
| Permissions (delegated, as the user) | On the Agent Identity: Graph `User.Read` + Purview scopes, Work IQ Mail/SharePoint/Admin365, AI Gateway `Data.All`. Bot app → Blueprint. Exchange app → ARM MCP `MCP.Access`. Extra permissions the CLI puts on the Blueprint are removed |
| Azure (new resource group) | Container App + environment, container registry, Log Analytics, 2 managed identities, **Microsoft Foundry** resource + project + model deployment (keys disabled), **Azure AI Gateway** with tool servers `arm` (3 read tools) and `learn`, Azure Bot with Teams channel and SSO connection |
| Your machine | `.azure/<name>/appPackage/<agent>.zip`: the Teams / Copilot app package |

At the end you should see `✓ …/api/health: ok`, `✓ ARM MCP through the gateway as you … arm_execute_query OK` and the
package path. The client secret that the Agent 365 CLI creates for the Blueprint is masked in the output and deleted;
the agent doesn't use it.

## 5. After deployment (portal steps)

### 5.1 Publish the app (required)
1. **Teams admin center → Teams apps → Manage apps → Upload new app**, then select
   `.azure/<name>/appPackage/<agent>.zip`. The `.azure` folder is hidden in Finder; press **Cmd+Shift+.** to show it.
   Check that the app name is **`<Agent-Name>`**.
2. If it lands under **Pending approval**, open it and **Publish**. Its status must be **Allowed**.
3. In Copilot: **Plugins** → search `<Agent-Name>` → **Add** → open it.

The error *"Must upload a newer version …"* means this package is already uploaded; go to step 2 instead. To change the
package later, run `azd env set TEAMS_APP_VERSION 1.0.1` and then `pwsh ./scripts/New-MafOboTeamsPackage.ps1`, and
upload the new zip.

### 5.2 Purview DLP for the agent (required for blocking)
Without a policy, Purview audits the agent but blocks nothing. The default "Protect sensitive M365 Copilot
interactions" policy covers Microsoft 365 Copilot only, not custom agents. DLP for an Entra-registered AI app is
**PowerShell only**; run the script in your own terminal (browser sign-in as a Compliance or Global Administrator):

```bash
pwsh ./scripts/New-MafOboDlpPolicy.ps1 -UserPrincipalName <admin-upn>
# more types: -SensitiveInfoTypes 'Credit Card Number','International Banking Account Number (IBAN)'
```

It reads `AGENT_NAME` and `AGENT_IDENTITY_APP_ID` from the azd environment and creates:

| Object | Setting |
|---|---|
| Policy `<Agent> AI DLP` | `-EnforcementPlanes Application`, `-Mode Enable`, location = the Agent Identity app ID (`Workload Applications`, `LocationSource Entra`, `LocationType Individual`) |
| Rule `<Agent> block sensitive prompts` | Content contains Credit Card Number → `RestrictAccess UploadText = Block`, alert on |

Rerunning is safe; it keeps an existing policy and rule. `DistributionStatus` shows `Pending` until the policy applies
(up to about an hour): `Get-DlpCompliancePolicy -Identity "<Agent> AI DLP" -DistributionDetail`. For Entra-registered
apps, DLP blocks **prompts** (the user's text and every tool result the agent sends to the model) by sensitive
information type. Responses are audited, not blocked, and label-based DLP isn't supported for custom agents.
Pattern: [New-DlpComplianceRule example 4](https://learn.microsoft.com/powershell/module/exchange/new-dlpcompliancerule#example-4).

### 5.3 Purview DSPM: capture the agent's prompts and responses (recommended)
For apps that aren't Copilot, Purview keeps prompt and response text only when a **collection policy with content
capture** covers **Enterprise AI**
([considerations](https://learn.microsoft.com/purview/data-security-posture-management-considerations#activity-explorer-events-in-data-security-posture-management),
[content capture](https://learn.microsoft.com/purview/collection-policies-solution-overview#content-capture-for-ai-interactions)).
The one-click setup in the **current DSPM** creates it. DSPM for AI (classic), which older docs describe, is retired
on 30 January 2027.

Requirements: Global Administrator, Entra Compliance Administrator or the Purview Compliance Administrator role group
([permissions](https://learn.microsoft.com/purview/data-security-posture-management-permissions)); Purview E5 (or
equivalent) licences; Purview pay-as-you-go billing. Done in the portal (about 2 minutes):

1. Open [purview.microsoft.com](https://purview.microsoft.com) and close the welcome dialogs. Select **DSPM** (left bar,
   or **Solutions → DSPM**).
   ![Purview home](img/dspm/01-purview-home.png)
2. DSPM opens **Complete setup to unlock the unified DSPM experience**. **Auditing and analytics** should say
   *Enabled*. The red "Permissions needed to turn on auditing" banner means your account can't **read** the audit
   status; auditing is on by default. Confirm it with `Connect-ExchangeOnline` and then
   `Get-AdminAuditLogConfig | fl UnifiedAuditLogIngestionEnabled` (must be `True`). Under **Collection policies for AI**,
   select **Edit**.
   ![Complete setup](img/dspm/02-dspm-complete-setup.png)
3. Three one-click policies are listed, all on.
   ![Select collection policies](img/dspm/03-collection-policies-edit.png)
4. Optional: **View details** under **Capture interactions for enterprise AI apps** shows what it creates
   (*DSPM for AI - Capture interactions for enterprise AI apps*), and that it's audit-only with no effect on users. Select **OK**.
   ![Enterprise AI policy details](img/dspm/04-enterprise-ai-policy-details.png)
5. Keep **Capture interactions for enterprise AI apps** **On**; this is the one this agent needs. Keep
   **Copilot experiences** on if you also want Copilot captured. Turn **Detect sensitive info shared with AI via
   network** **Off** unless you have a network security integration. Select **Confirm**. The card on the next
   screen still says "3 collection policies" (the text doesn't refresh); the switches are what's applied.
   ![Network policy off](img/dspm/05-network-policy-off.png)
6. Select **Start setup**.
   ![Setup in progress](img/dspm/06-setup-in-progress.png)
7. Wait for **Congrats, you've completed your setup tasks**, then **Close**. The setup dialog can open again on other
   DSPM pages; ignore it.
   ![Setup complete](img/dspm/07-setup-complete.png)
8. Check: **Data Loss Prevention → Classifiers → Collection policies** lists
   *DSPM for AI - Capture interactions for enterprise AI apps* (enforcement plane **Application**, mode **On**).
   ![Collection policies](img/dspm/08-collection-policies-list.png)
9. Select the policy. It must show **Content contains - All classifiers**, both text activities, **Where to apply:
   Enterprise AI**, **Content Capture: On**.
   ![Policy settings](img/dspm/09-enterprise-ai-policy-settings.png)

**Read prompts and responses sooner with eDiscovery.** The captured text is stored in each user's mailbox and is
searchable before DSPM shows it (about 10 hours after setup in testing, while DSPM still said "No data available yet"):
add yourself to the **eDiscovery Manager** role group, then **eDiscovery → Cases → Create case → Create a search** →
add the user's mailbox (**Mailboxes only**) → keyword
`ItemClass=IPM.SkypeTeams.Message.ConnectedAIApp.Entra.<agent-identity-app-id>` → **Run query** → **Add to review set**
→ open an item → **Plain text**
([Learn](https://learn.microsoft.com/purview/developer/how-to-test-an-ai-application-integrated-with-purview-sdk#scenario)).
Tool calls and tool results are captured as separate items alongside the user's prompts and the final replies.

PowerShell check (in a `Connect-IPPSSession` session):
`Get-FeatureConfiguration -FeatureScenario KnowYourData | ft Name, Mode, Enabled`.

Captured prompts and responses appear for interactions **after** the policy was created, in **DSPM → Discover →
Activity explorer → AI activities** (AI interaction events), not in the audit log search. Allow up to a day for the
first data ("No data available yet" until then); the agent also appears under **Discover → Apps and agents**. To read the prompt text, a viewer needs
**Content Explorer Content Viewer** or **Purview Data Security AI Content Viewer**; Global Administrator alone isn't
enough.

### 5.4 Azure tools for other users
Each person needs **AI Gateway Tools User** on the `arm` and `learn` tool servers, plus their own Azure RBAC (for example
Reader) on what they should see. Use a group:
`azd env set AI_GATEWAY_TOOL_USERS <group-objectId>` and then `azd provision`.

### 5.5 Optional
- Microsoft 365 admin center → **Agents → Settings → Gateways**: connect the AI Gateway, so its tools appear in Agent 365.
- Defender: a real-time **Block** rule for agent tool verdicts (the gateway's tool threat protection and the Work IQ tools).

## 6. Test

Open the agent in Copilot or Teams. The first message shows a sign-in card; sign in once. Then try:

| Prompt | Proves |
|---|---|
| "Who am I?" | Sign-in and on-behalf-of (Graph) |
| "Show my latest 3 emails" | Work IQ Mail as you |
| "Find a document about <topic> in SharePoint and tell me its sensitivity label" | Work IQ SharePoint |
| "List my Azure resource groups" | ARM MCP through AI Gateway, with your Azure RBAC |
| "What is Azure AI Gateway? Use Microsoft Learn." | Learn through AI Gateway |
| A prompt containing a test credit card number (after 5.2 has applied) | Purview DLP block |
| "Save a text file named notes.txt in my OneDrive with the content: test" | Approval card: **Approve** creates the file, **Reject** creates nothing (unless `MCP_APPROVAL_TOOLS none`) |
| "Create a resource group called test-rg" | Refused by the AI Gateway; nothing is created |

### 6.1 Negative tests (optional): what you still see without Purview or telemetry

These show what each Microsoft control sees when one integration is switched off. Each test switches one setting
on the running agent (a new Container App revision in about a minute; no code change, no `azd up`) and switches it
back afterwards. Run them one at a time, as a user who already uses the agent, in PowerShell (`pwsh` on macOS):

```powershell
$rg   = azd env get-value AZURE_RESOURCE_GROUP
$app  = az containerapp list -g $rg --query "[0].name" -o tsv
$fqdn = az containerapp show -g $rg -n $app --query properties.configuration.ingress.fqdn -o tsv
Invoke-RestMethod "https://$fqdn/api/health"    # baseline: purview and a365_observability are True
```

**Test A: agent without Purview**

```powershell
az containerapp update -g $rg -n $app --set-env-vars ENABLE_PURVIEW=false
Invoke-RestMethod "https://$fqdn/api/health"    # repeat until purview is False
```

In a **new chat**, send the test credit card prompt. It is **not** blocked: the agent answers. Then switch it back:

```powershell
az containerapp update -g $rg -n $app --set-env-vars ENABLE_PURVIEW=true
```

**Test B: agent without Agent 365 telemetry**

```powershell
az containerapp update -g $rg -n $app --set-env-vars ENABLE_A365_OBSERVABILITY=false
Invoke-RestMethod "https://$fqdn/api/health"    # repeat until a365_observability is False
```

In a **new chat**, send "Who am I?", "Show my latest 3 emails" and the test credit card prompt. The chat works
normally and the card prompt is still blocked. Then switch it back:

```powershell
az containerapp update -g $rg -n $app --set-env-vars ENABLE_A365_OBSERVABILITY=true
Invoke-RestMethod "https://$fqdn/api/health"    # purview and a365_observability both True again
```

**What to check** in Defender XDR → Advanced hunting (`CloudAppEvents`, `EntraIdSignInEvents`) about 15–20 minutes
later:

| Records | Normal | Test A (no Purview) | Test B (no telemetry) |
|---|---|---|---|
| Agent turn, model and tool records (`InvokeAgent`, `InferenceCall`, `ExecuteToolBySDK`) | Yes | Yes | **No** |
| Purview prompt and response records (`ConnectedAIAppInteraction`) | Yes | **No** | Yes |
| DLP match (`DLPRuleMatch`) for the card prompt | Yes | **No** | Yes |
| Copilot host record (`CopilotInteraction`), AI Gateway tool calls, Entra sign-ins | Yes | Yes | Yes |

If you forget to switch a setting back, the next `azd provision` resets both to on (they're fixed in the template).

## 7. Operate

| Task | Command |
|---|---|
| Deploy code changes | `azd deploy` |
| Change settings | `azd env set <NAME> <value>`, then `azd provision` |
| Repair or re-check | `azd up` again (safe: it only adds what is missing) |
| Another copy (another tenant or a second agent) | `azd env new <other>`, then `azd up` |
| Logs | `az containerapp logs show -g <rg> -n <app> --follow` |
| Health | `https://<app-host>/api/health` |

Running cost: an always-on Container App (1 replica), Basic container registry, Log Analytics, Azure AI Gateway
(Standard), and model tokens only when used. Azure Bot F0 is free. Check current prices with the Azure pricing
calculator for your region.

## 8. Remove

```bash
azd down --purge                                  # Azure resources (whole resource group)
cd .azure/<name>/a365 && CI=true a365 cleanup     # Blueprint, Agent Identity, registration
az ad app delete --id <BOT_APP_ID>                # Bot app
az ad app delete --id <ARM_EXCHANGE_APP_ID>       # exchange app
```
Then delete the app in the Teams admin center and the DLP policy, if you created one.

## 9. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `azd up` stops with "Device code authentication failed: … expired" | A sign-in code wasn't entered within 15 minutes | Run `azd up` again and watch for the code |
| Preflight FAIL "resource group already exists" | The name is taken by something this environment didn't create | `azd env set AZURE_RESOURCE_GROUP <new-name>` |
| Preflight FAIL "model quota" | Not enough GlobalStandard TPM in `FOUNDRY_LOCATION` | Another region or model (`FOUNDRY_LOCATION`, `MODEL_NAME`, `MODEL_VERSION`, `MODEL_CAPACITY`) |
| Copilot shows "The agent may still be processing…" and nothing arrives | You opened a **different** app (for example one built for another tenant), or the app isn't published to you | Open the agent from Plugins; its chat URL must end in your `BOT_APP_ID`. Check Manage apps (5.1) |
| "Must upload a newer version …" | Same package already uploaded | Approve or publish the existing one, or bump `TEAMS_APP_VERSION` |
| Azure tools: "I don't have access" or a 403 | The user lacks AI Gateway Tools User or Azure RBAC | 5.4. Role changes take a few minutes to apply |
| Post-deploy "Health check failed: … Timeout of 180 seconds" | First container start is still pulling the image | Open `<endpoint>/api/health` a minute later; it should return `ok` |
| Post-deploy "ARM MCP check failed" right after deployment | The new role or consent hasn't applied yet | Run `pwsh ./scripts/New-MafOboTeamsPackage.ps1` again after a few minutes |
| DLP never blocks | No policy for the agent's identity, or still applying | 5.2. Wait up to about an hour |
| DSPM shows "Permissions needed to turn on auditing" | Your account can't read the audit status (Exchange role groups) | Check `Get-AdminAuditLogConfig`; if `True`, continue (5.3 step 2) |
| Agent 365 Activity tab shows "No data" | You opened the Teams app entry (`<Agent>`) | Open the registration entry **`<Agent> Agent`** → Activity (sessions, users, exceptions) |
| Purview audit search or Activity explorer: "Failed to load data" | Your account is in no Purview role group (Global Admin alone wasn't enough in testing) | Purview → **Settings → Roles and scopes → Role groups** → **Audit Reader** → Edit → Choose users → Save; same for **Data Security AI Content Viewers** to read prompts ([steps](https://learn.microsoft.com/purview/purview-permissions#manage-role-groups)). PowerShell: `Add-RoleGroupMember -Identity AuditReader -Member <upn>` in `Connect-IPPSSession`. Applied within minutes in testing |
| Advanced hunting `CloudAppEvents` is empty | Microsoft 365 activity isn't flowing to Defender for Cloud Apps | Check the Microsoft 365 app connector in Defender (Settings → Cloud apps → App connectors) |
| No prompt text in Activity explorer | No content-capture collection policy for Enterprise AI, or viewer lacks the content-viewer role | 5.3 |
| Working in two tenants on one machine | `az` and `azd` share one login | Use separate profiles in each terminal: `export AZURE_CONFIG_DIR=~/.azure-<tenant> AZD_CONFIG_DIR=~/.azd-<tenant>` |

**Known limits:**
- **Word documents:** Word, Excel and PowerPoint files come back from Work IQ as raw packages, so the agent can find
  them and their labels but can't summarise their content.
- **Large mail searches:** Work IQ mail searches over 51 KB fail; ask for fewer messages.
- **Encrypted files:** the agent can't decrypt files with an encrypting label, so they stay unreadable to it, which is
  intended.

## 10. Handover checklist (for the person sending this to the customer)

- [ ] Send the clean folder (no `.azure/`, `.env`, `a365*.json`, other tenants' `appManifest/` files, `docs/` logs or our tenant screenshots in `docs/img/deploy`). This gives about 60 files and contains no tenant IDs:
  ```bash
  cd agents/agent-framework
  zip -r ~/Desktop/MAF-OBO-customer.zip MAF-OBO \
    -x 'MAF-OBO/.azure/*' 'MAF-OBO/.env' 'MAF-OBO/a365.config.json' 'MAF-OBO/a365.generated.config*.json' \
       'MAF-OBO/appManifest/maf-obo.zip' 'MAF-OBO/appManifest/manifest.json' 'MAF-OBO/docs/*.log' \
       'MAF-OBO/docs/*.json' 'MAF-OBO/docs/*.jsonl' 'MAF-OBO/docs/sentinel-*' 'MAF-OBO/docs/TEST-PLAN-*' 'MAF-OBO/docs/img/deploy/*' 'MAF-OBO/docs/img/signin/*' \
       '*/__pycache__/*' '*/.pytest_cache/*' '*.DS_Store'
  ```
- [ ] Send this guide (`docs/CUSTOMER-DEPLOYMENT-GUIDE.md`).
- [ ] Agree on who has Global Admin and subscription Owner on deployment day (one person can do everything).
- [ ] Confirm Frontier enrolment, Agent 365 licensing and Purview pay-as-you-go before the session.
- [ ] Agree on `AGENT_NAME`, the region and who gets the Azure tools (`AI_GATEWAY_TOOL_USERS`).
