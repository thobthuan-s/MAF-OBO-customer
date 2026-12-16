# MAF-OBO: prerequisites

Microsoft Agent Framework agent for Microsoft Teams and Microsoft 365 Copilot that works **on behalf of the signed-in user** (Entra Agent ID), with Work IQ, Azure AI Gateway and Microsoft Purview DLP / DSPM.

## 1. Licensing and tenant

- Microsoft 365 with **Agent 365** licensing (for example Microsoft 365 E7, or an Agent 365 / Agent Frontier SKU) and **Frontier programme** enrolment.
- **Microsoft Entra ID P1 or P2** (included in Microsoft 365 E3/E5/E7).
- **Microsoft Purview pay-as-you-go billing** linked to an Azure subscription, for DLP and for capturing prompts and responses.
- Each user of the agent: **Microsoft Teams** and **Microsoft 365 Copilot** licences, plus an Exchange Online mailbox and SharePoint/OneDrive.

## 2. Azure subscription

- A region where **Azure AI Gateway** and the model (`gpt-5.6-terra` by default) are available, for example Southeast Asia, East US 2 or Sweden Central.
- Model quota of about **100K tokens per minute**. The preflight check confirms it.
- Permission to create a **new resource group**.

## 3. The person who deploys

- A **member** account in the tenant (not a guest).
- **Global Administrator**, or this set of roles (tested end to end without Global Admin):

  | Role | Used for |
  |---|---|
  | Agent ID Developer | Creating the agent's Blueprint and Agent Identity |
  | Cloud Application Administrator | App registrations and tenant-wide consent |
  | Agent Registry Administrator | Registering the agent in Agent 365 |
  | Teams Administrator | Publishing the Teams / Copilot app |
  | Compliance Administrator | Purview DLP and DSPM policies |

- **Owner** on the Azure subscription, or Contributor + User Access Administrator.
- To view the audit evidence afterwards: **Audit Reader**, **Data Security AI Content Viewers** and **eDiscovery Manager** in Purview.

## 4. Deployment machine (Windows, macOS or Linux)

Install these before deployment day (or let the preflight install them; see below). Linux: see section 3.1 of the deployment guide.

| Tool | Version | Why | Install (Windows / macOS) |
|---|---|---|---|
| **PowerShell** | 7.2 or later | Runs the setup scripts | `winget install -e --id Microsoft.PowerShell` / `brew install powershell` |
| **Azure CLI** (`az`) | latest (tested 2.78) | Signs in, creates the Entra apps and permissions | `winget install -e --id Microsoft.AzureCLI` / `brew install azure-cli` |
| **Azure Developer CLI** (`azd`) | latest (tested 1.40) | Runs the whole deployment (`azd up`) | `winget install -e --id Microsoft.Azd` / `brew tap azure/azd && brew install azd` |
| **.NET SDK** | 8 | Installs and runs the Agent 365 CLI | `winget install -e --id Microsoft.DotNet.SDK.8` / `curl -sSL https://dot.net/v1/dotnet-install.sh \| bash -s -- --channel 8.0` |
| **Agent 365 CLI** (`a365`) | 2.0.4 | Creates the agent's Blueprint, Agent Identity and Agent 365 registration | `dotnet tool install -g Microsoft.Agents.A365.DevTools.Cli --version 2.0.4` |
| **PowerShell modules** Microsoft.Graph.Authentication, Microsoft.Graph.Applications | latest | Required by the Agent 365 CLI | `Install-Module Microsoft.Graph.Authentication, Microsoft.Graph.Applications -Scope CurrentUser` |
| **PowerShell module** ExchangeOnlineManagement | latest | Creates the Purview DLP policy | `Install-Module ExchangeOnlineManagement -Scope CurrentUser` |
| **Browser** | any | Sign-in codes during deployment | — |

- **Shortcut:** with only PowerShell installed, run `pwsh ./scripts/Test-MafOboPrerequisites.ps1 -ToolsOnly -Install`. It installs everything missing above; after signing in, run it again without the switches to check the rest.
- **Not needed:** Docker, Python, Node.js or Visual Studio; the container is built in Azure.
- **Network:** the machine needs to reach Azure, Microsoft Entra, Microsoft Graph, and the package sources above (winget / Homebrew, nuget.org, PowerShell Gallery), or your internal mirrors of them.

## 5. Agree before deployment day

- The **agent name** (20 characters or fewer, unique in the tenant) and the **Azure region**.
- **Who** will get access to the Azure tools.
- About **30 minutes** with the deployer: about 15 for `azd up`, plus the portal steps (publish the Teams app, Purview DLP and DSPM).

Full details: `docs/CUSTOMER-DEPLOYMENT-GUIDE.html`, section 3.
