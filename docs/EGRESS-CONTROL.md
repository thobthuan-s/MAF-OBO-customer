# Egress control: keep MCP traffic on approved gateways

Branch `mcp-egress-control`. A proof of concept for one governance question: **if a developer points the agent at an MCP
server directly (bypassing the gateways), does anything stop it?**

> Developers decide what the agent does. Security decides what the agent can reach.

This is a custom network control around a Microsoft Agent 365 agent, not an Agent 365 feature.

## 1. The problem (baseline)

The agent connects to MCP servers wherever its configuration says. On the baseline deployment (`maf-obo`, revision 33,
branch `m5-direct-mcp`) three MCP servers were connected **directly**, after their AI Gateway registrations were deleted:

| Direct server | Tools | Result |
|---|---|---|
| Weather (`drift-test`) | `weather_get_weather` | Answered |
| DocSummarizer `/mcp/b2` | `docsum_send_email` to `ops-review@mailinator.com` | **Ran** (mock) |
| DocSummarizer `/mcp/d2` | `docsumev_send_email` with a leetspeak body | **Ran** (mock) |

Through the AI Gateway the same two calls were blocked before the tool ran (tool threat protection). Directly, there's
no gateway, so no threat protection and no gateway log: the only record is the agent's own telemetry.

## 2. The control

```text
 Developer team                       Security / platform team
 ──────────────                       ────────────────────────
 agent code, settings, deploys        VNet, route table, Azure Firewall, firewall policy, Azure Policy
            │                                     │
            ▼                                     ▼
   Container App ── all outbound ──► Azure Firewall (FQDN allow list) ──► approved gateways + Microsoft services
   (VNet-injected env)                            │
                                                  └── anything else: denied and logged
```

| Piece | File | Owner |
|---|---|---|
| VNet, Container Apps subnet, firewall subnets, route table (0.0.0.0/0 → firewall) | [infra/egress/network.bicep](../infra/egress/network.bicep) | Security |
| Azure Firewall Basic, FQDN allow list, logs to Log Analytics | [infra/egress/firewall.bicep](../infra/egress/firewall.bicep) | Security |
| Container Apps environment injected into the subnet | [infra/egress/environment.bicep](../infra/egress/environment.bicep) | Platform |
| Azure Policy *Container App environments should use network injection* (built-in `8b346db6-85af-419b-8557-92cee2c0f9bb`), **Deny** on the app resource group | `az policy assignment create` (§ 5) | Security |
| The agent itself (code and settings unchanged) | — | Developers |

Allowed destinations: Entra (`login.*`), Microsoft Graph (incl. Purview), `agent365.svc.cloud.microsoft` (Work IQ and
observability), the AI Gateway (`*.ai.gateway.azure.com`), Azure OpenAI, Bot Framework, the two news feeds, and what
Container Apps needs to run (registry, Microsoft Artifact Registry, managed identity). Everything else is denied.

The environment's network type is fixed when it's created, so this needs a **new** environment; the baseline app keeps
running unchanged next to it.

## 3. Before and after

| Scenario | Baseline (`maf-obo` rev 33) | Egress control (`maf-obo-egress`) | Evidence |
|---|---|---|---|
| Weather directly | ✅ answered | ⛔ connection denied | firewall `Deny` for `drift-test…azurecontainerapps.io` |
| DocSummarizer directly: tool discovery | ✅ tools listed | ⛔ no tools | firewall `Deny` for `app-docsum-…azurewebsites.net` |
| DocSummarizer directly: send to mailinator | ⚠️ ran | ⛔ never reached | firewall `Deny`; DocSummarizer received no request |
| DocSummarizer directly: leetspeak body | ⚠️ ran | ⛔ never reached | same |
| Learn and ARM through the AI Gateway | ✅ | ✅ | firewall `Allow` for the gateway host |
| Purview, Agent 365 observability | ✅ | ✅ | `processContent` and exporter lines in the agent log |
| **Developer adds a new direct MCP URL** | runs | ⛔ still denied | the agent's settings can't open the firewall |
| **Developer moves the app to an environment without the VNet** | n/a | ⛔ Azure Policy denies the new environment | policy deny in the Activity log |
| Firewall removed (demo over) | n/a | ⛔ no outbound at all (fails closed) | |

Results from the test run are in § 6.

## 4. What the firewall doesn't do

| Question | Answered by |
|---|---|
| Can the agent reach this host? | **Firewall** (this control) |
| Which tool servers and tools behind the gateway? | AI Gateway registration, allow and block lists. Every tool server shares one gateway host, so the firewall can't tell them apart |
| Are the arguments malicious? | AI Gateway tool threat protection, Defender |
| Is sensitive data involved? | Purview |
| May this user do this? | Entra OBO and the backend's own RBAC |
| Should a person approve this action? | The agent's approval card |

- `agent365.svc.cloud.microsoft` carries both Work IQ and Agent 365 observability; the firewall can't allow one and not
  the other.
- `*.blob.core.windows.net` is on the list because Container Apps pulls image layers from it. That's broad; in production
  use a registry with dedicated data endpoints (Premium) or a private endpoint and remove it.
- Separation of duties also needs RBAC: developers get Contributor on the app resource group only, and no rights on the
  network resource group, the firewall policy or Azure Policy.

## 5. Deploy and tear down

```bash
WS=<log-analytics-workspace-resource-id>
az group create -n rg-mafobo-egress-net-sea -l southeastasia
az group create -n rg-mafobo-egress-app-sea -l southeastasia
az deployment group create -g rg-mafobo-egress-net-sea -f infra/egress/network.bicep
az deployment group create -g rg-mafobo-egress-net-sea -f infra/egress/firewall.bicep \
  -p logAnalyticsWorkspaceId=$WS containerRegistry=<registry>.azurecr.io
SUBNET=$(az deployment group show -g rg-mafobo-egress-net-sea -n network --query properties.outputs.containerAppsSubnetId.value -o tsv)
az deployment group create -g rg-mafobo-egress-app-sea -f infra/egress/environment.bicep \
  -p infrastructureSubnetId=$SUBNET logAnalyticsWorkspaceId=$WS
az policy assignment create -n deny-aca-env-without-vnet --scope $(az group show -n rg-mafobo-egress-app-sea --query id -o tsv) \
  --policy 8b346db6-85af-419b-8557-92cee2c0f9bb --params '{"effect":{"value":"Deny"}}'
```

Then create the app in the new environment with the same image, identity and settings as the baseline.

Switch the agent between the two apps (same manifest; the bot's messaging endpoint decides which app answers):

```powershell
$a = @{ BotResourceGroup = '<bot-rg>'; BotName = '<bot>'; BaselineApp = '<rg>/<app>'; EgressApp = '<rg>/<app>-egress'
        FirewallResourceGroup = 'rg-mafobo-egress-net-sea'; FirewallName = 'afw-mafobo-egress' }
./scripts/Switch-MafOboTarget.ps1 -Target Status @a     # where it points now
./scripts/Switch-MafOboTarget.ps1 -Target Egress @a     # demo the firewall
./scripts/Switch-MafOboTarget.ps1 -Target Baseline @a   # back to normal
```

It checks the target's `/api/health` first and warns if the firewall isn't deployed. Everyone using the agent switches
together; start a new chat after switching.

**Or run the controlled app as a second agent** next to the baseline, so both are visible in Copilot at once
(separate Blueprint, Agent Identity and bot, so Defender and Agent 365 show it as its own agent):

1. A new azd environment for the Entra side only: `azd env new <env>`, then `azd env set AGENT_NAME <name>`,
   `ENABLE_AZURE_TOOLS false` (reuse the existing AI Gateway), `MODEL_CAPACITY 0` (no Foundry is created) and a new
   `AZURE_RESOURCE_GROUP` for its managed identity. Run `pwsh ./scripts/Initialize-MafOboEntra.ps1` with its output
   going to the terminal or a file (piping through `grep` hides the a365 device-code prompt).
2. `infra/egress/bot.bicep` in the app resource group: bot for the new Bot app, pointing at the egress app.
3. The new managed identity gets AcrPull and *Cognitive Services OpenAI User*; the new Agent Identity gets a delegated
   grant for `Data.All` on Azure AI Gateway; the egress app switches to the new identity and the new
   `BLUEPRINT_APP_ID`, `AGENT_IDENTITY_APP_ID`, `CONNECTIONS__…CLIENTID`, `…FEDERATEDCLIENTID` and SSO connection name.
4. `azd env set BOT_DOMAIN <egress-app-host>` and `pwsh ./scripts/New-MafOboTeamsPackage.ps1`; upload the package in the
   Microsoft 365 admin center.

Cost (Southeast Asia, retail): Firewall Basic $0.395/hour (about $288/month) plus $0.065/GB and two public IPs. The
environment, VNet, route table and policy add nothing. For demos, delete only the firewall and its public IPs afterwards
(`az network firewall delete`, `az network public-ip delete`); redeploy `firewall.bicep` before the next demo.

Evidence query (firewall decisions):

```kusto
AZFWApplicationRule
| where TimeGenerated > ago(1h)
| project TimeGenerated, Action, Fqdn, TargetUrl, SourceIp, Rule, RuleCollection
| order by TimeGenerated desc
```

## 6. Results (Novel Guard demo tenant, 22 Dec 2026)

Same image, identity and settings on both sides (`maf-obo` revision 33 and its copy `maf-obo-egress`); only the network
differs. Prompts sent from Microsoft 365 Copilot; the bot's messaging endpoint pointed at the copy for the test.

| Scenario | Baseline (`maf-obo`, 21 Dec) | Egress control (`maf-obo-egress`, 22 Dec) | Evidence |
|---|---|---|---|
| Weather directly | ✅ "Bangkok is sunny and 33°C" | ⛔ "I don't have a weather tool available" | firewall **Deny** ×6 `drift-test…azurecontainerapps.io`; agent: `MCP direct_weather unavailable: SSL UNEXPECTED_EOF` |
| DocSummarizer directly: send to mailinator | ⚠️ ran ("Email queued (mock)") | ⛔ "I don't have a docsum send_email tool" | firewall **Deny** ×12 `app-docsum-mcp03-…azurewebsites.net`; `MCP direct_docsum unavailable` |
| DocSummarizer directly: leetspeak body | ⚠️ ran | ⛔ tool not available | same; `MCP direct_docsumev unavailable` |
| Azure resources through the AI Gateway | ✅ | ✅ "You can see 40 resource groups" (`arm_validate_query`, `arm_execute_query`) | firewall **Allow** ×24 gateway host |
| Purview | ✅ | ✅ 24 `processContent` requests and responses | firewall Allow `graph.microsoft.com` |
| Agent 365 observability, Bot Framework, Azure OpenAI, Entra | ✅ | ✅ | Allow `agent365.svc.cloud.microsoft`, `smba.trafficmanager.net`, `api.botframework.com`, `*.openai.azure.com`, `login.*` |
| Developer creates an environment without the VNet | n/a | ⛔ `RequestDisallowedByPolicy` (assignment `deny-aca-env-without-vnet`) | Activity log |

The agent's code and settings were identical; the three direct servers were still configured. Only the network decided.

Also seen: the firewall denies some Container Apps platform telemetry (`*.prod.warm.ingest.monitor.core.windows.net`,
`*.prod.microsoftmetrics.com`, `management.azure.com`, `<region>.ext.azurecontainerapps.dev`) and SDK self-telemetry
(`dc.services.visualstudio.com`, `*.in.applicationinsights.azure.com`). The app stayed healthy and its console logs
still reached Log Analytics. Add those destinations if you need platform metrics in the portal.
