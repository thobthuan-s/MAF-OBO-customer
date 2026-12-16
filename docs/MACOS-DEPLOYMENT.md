# Deploy MAF-OBO from macOS

Use the same repository and deployment scripts on macOS and Windows. The agent runs in Azure Container Apps,
not on your Mac. Azure builds the container, so you don't need Docker or Python locally.

| Step | macOS | Windows |
|---|---|---|
| Install PowerShell 7.2+ | Homebrew | WinGet |
| Run the examples | Terminal (zsh), calling `pwsh` for scripts | [PowerShell quick start](../README.md#deploy-to-another-tenant-azd) |
| Sign in to the Microsoft-managed Agent 365 CLI app | Device code | Windows account picker (WAM) |
| Deploy and publish | `azd up`, then upload the generated Teams ZIP | Same |

## 1. Prepare the Mac

Check the [customer prerequisites](CUSTOMER-PREREQUISITES.md) for licensing, deployment roles and model quota.
Have the target tenant ID or domain and Azure subscription ID ready. Use the same account for both sign-ins.

Install [Homebrew](https://brew.sh/) if needed, then run these commands in **Terminal (zsh)**:

```zsh
brew install --cask powershell
pwsh --version
```

Clone the repository, or [download the source ZIP](https://github.com/thobthuan-s/MAF-OBO-customer/archive/refs/heads/main.zip)
and open Terminal in the extracted folder containing `azure.yaml`. Skip the clone commands if you used the ZIP.

```zsh
git clone https://github.com/thobthuan-s/MAF-OBO-customer.git
cd MAF-OBO-customer
```

Both get the `main` branch. To deploy a branch that isn't merged yet, clone it by name, for example
`git clone -b scorecard-controls https://github.com/thobthuan-s/MAF-OBO-customer.git`, or download
`archive/refs/heads/<branch>.zip`. The branch must be pushed to GitHub first.

## 2. Install missing tools

```zsh
pwsh ./scripts/Test-MafOboPrerequisites.ps1 -ToolsOnly -Install
```

This checks only the local tools, so it needs no sign-in yet. `-Install` installs whatever is missing (Azure CLI,
Azure Developer CLI, .NET 8, Agent 365 CLI and PowerShell modules) without prompting; omit it to review the list
first. It ends with **"Tools ready"**. On managed Macs, make sure the approved NuGet and PowerShell package sources
are available.

If the installer puts .NET in `~/.dotnet`, add the `DOTNET_ROOT` and `PATH` exports it prints to `~/.zshrc`.
Reopen Terminal if needed and return to the project folder.

## 3. Sign in and choose the target

```zsh
read -r 'tenant?Tenant ID or domain: '
read -r 'subscription?Azure subscription ID: '
az login --tenant "$tenant"
azd auth login --tenant-id "$tenant"
az account show --subscription "$subscription" --query '{tenant:tenantId,subscription:id,name:name}' -o table
```

There are two sign-ins because they're two tools: `az` (used by the Entra setup script) and `azd` (creates the
Azure resources). Use the same account for both. Verify the tenant and subscription before continuing. For a **new deployment**, replace the example environment,
app region and agent name as needed. Use a unique agent name of at most 20 characters.

```zsh
azd env new pilot --location southeastasia --subscription "$subscription"
azd env set AGENT_NAME "Pilot-Assistant"
```

For an **existing deployment** in this checkout, use `azd env select pilot` instead, substituting its environment name.

**Write controls (on by default).** The agent has one write tool: it can create a small text file in SharePoint or
OneDrive (`createSmallTextFile`), and only after the user approves a card bound to that exact call. It needs no extra
permissions, because the agent already has delegated access to the Work IQ SharePoint server. Every other SharePoint
write tool (share, delete, move, upload) stays hidden. The Azure tools include one gateway-blocked tripwire
(`arm_create_or_update_resource_group`) whose calls are always refused, so a create attempt is recorded as a policy
denial. To deploy with no write tool at all, set this before deploying:

```zsh
azd env set MCP_APPROVAL_TOOLS none
```

## 4. Validate and deploy

Now that you're signed in, run the full check (roles, licences, Agent 365 CLI, Work IQ servers, model quota):

```zsh
pwsh ./scripts/Test-MafOboPrerequisites.ps1
```

Resolve every `FAIL` and review warnings before deploying. Confirm the selected Work IQ servers are **Ready**.
An unreadable catalog does not confirm availability. The default Foundry model requires 100K TPM in `eastus2`,
independent of the app region. See the [quick start](../README.md#deploy-to-another-tenant-azd) for configuration options.

**Device sign-in:** During validation or deployment, the Agent 365 CLI may display a device code. For each
sign-in you initiated, open [Microsoft device login](https://login.microsoft.com/device) and enter the code
within 15 minutes. If tenant policy blocks device codes, use an approved sign-in method such as native Windows
with WAM. Do not disable the policy.

The next command provisions billable Azure resources and creates Entra identities. Review the
[telemetry settings](../infra/main.bicep) before using customer data: sensitive-content telemetry is on by default.

```zsh
azd up
```

Stay at the terminal for prompts. Check for `/api/health: ok`, a successful ARM check if Azure tools are enabled,
and the Teams ZIP path. The ARM check lists four tools: the three read tools and the blocked tripwire. These checks
can report warnings even when `azd up` finishes successfully.

## 5. Publish and test

1. Open the generated package folder in Finder. For the example environment, run `open .azure/pilot/appPackage`.
   Press **Command + Shift + Period** to toggle hidden folders in Finder or the file picker.
2. In [Teams admin center](https://admin.teams.microsoft.com/), go to **Teams apps > Manage apps > Upload new app**.
   Upload `pilot-assistant.zip` from that folder, **not** the source ZIP. Have a Teams administrator publish and allow it.
3. Add **Pilot-Assistant** in Teams or Microsoft 365 Copilot. Sign in and ask **Who am I?** to verify delegated access.
   Try **Show my latest three emails** for Work IQ and **List my Azure resource groups** for Azure access.
   While it works, the agent shows **Working on it…**; the first reply in a brand-new Copilot chat can need a
   page reload to appear.
4. Check the controls:
   - **Create a resource group called test-rg in my default subscription**: the agent says your organization's
     security policy blocked it, and no resource group is created.
   - **Share my latest document with someone@example.com**: the agent says it can't share files; no tool is called.
   - **Save a text file named notes.txt in my OneDrive with the content: test** (unless you set
     `MCP_APPROVAL_TOOLS none`).
     An approval card shows the file name, location and content. **Approve** creates the file; **Reject** creates
     nothing.
5. Follow the [post-deployment guide](CUSTOMER-DEPLOYMENT-GUIDE.md#5-after-deployment-portal-steps) to configure
   Purview DLP blocking, optional DSPM content capture and Azure tool access for other users.
6. Optional: run the [negative tests](CUSTOMER-DEPLOYMENT-GUIDE.md#61-negative-tests-optional-what-you-still-see-without-purview-or-telemetry)
   to see what Defender and Purview still record with Purview or telemetry switched off. The commands are PowerShell;
   run them in `pwsh`.
