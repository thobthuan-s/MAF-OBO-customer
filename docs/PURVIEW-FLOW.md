# How Purview DLP works in MAF-OBO

How MAF-OBO checks prompts, tool results and replies with Microsoft Purview, why a fetched email is blocked as
`uploadText`, and how the tenant's DLP policies apply to it. Verified against Learn and our test runs on 12 Dec 2026.

## The rule: direction relative to the model

Purview names content by which way it flows through the AI model, not by who asked for it
([Purview API tutorial](https://learn.microsoft.com/purview/developer/use-the-api#step-1-compute-protection-scopes-for-the-user)):

| Activity | Meaning in Purview | How the app must check it | In MAF-OBO |
|---|---|---|---|
| `uploadText` | "Prompts sent to the AI" | **Inline**: wait for the verdict before calling the model | The user's prompt, **and every tool result** (mail, SharePoint, Resource Graph, news) |
| `downloadText` | "Responses from AI" | Can be asynchronous | The model's tool-call requests and its final reply |

A tool result is data the agent is about to give to the model, so it's an upload, even when the user asked to
*retrieve* something.

## The flow for one turn

```mermaid
sequenceDiagram
    participant U as User (Teams)
    participant A as MAF-OBO (Purview chat middleware)
    participant P as Purview (Graph, as the user)
    participant M as Model
    participant T as Tool / MCP server

    A->>P: protectionScopes/compute (cached): which policies apply to this user and app?
    U->>A: Prompt
    A->>P: processContent uploadText (prompt)
    Note over A,P: Block here: the model is never called
    A->>M: Model call
    M-->>A: Tool call request
    A->>P: processContent downloadText (tool call)
    A->>T: Run the tool (as the user, OBO)
    T-->>A: Tool result
    A->>P: processContent uploadText (tool result, before the next model call)
    Note over A,P: Block here: the model never reads the result
    A->>M: Model call with the tool result
    M-->>A: Final answer
    A->>P: processContent downloadText (answer)
    A-->>U: Reply
```

Each check runs as the signed-in user: the middleware's token provider is the user's OBO Graph token, so Purview takes
the user from `oid`. The app being checked is identified by the Agent Identity app ID (`purview_app_location`).

When a check returns a block, the user gets `This request was blocked by Microsoft Purview policy.`

## Which middleware, and why

Agent Framework offers two Purview middlewares
([Learn](https://learn.microsoft.com/agent-framework/integrations/by-component/middleware/purview)):

| | Agent middleware (`PurviewPolicyMiddleware`) | Chat middleware (`PurviewChatPolicyMiddleware`), used here |
|---|---|---|
| Checks | User input and final response, once per run | The full request and response on **every model call** |
| Tool results | Not checked | "Tool results are evaluated on the next model call" |
| Blocked reply | May already be stored in history | Replaced before the turn is stored |

The chat middleware is what lets Purview stop sensitive tool data before the model reads it.

### Our wrapper: `purview_delta.py`

The stock chat middleware re-sends the **whole conversation** to Purview on every model call, one `processContent` per
message, one after another. That was ~80 Graph calls per turn and 6–12 s before each model call, plus duplicate audit
events. It also kept re-checking a blocked message replayed from session history, so one block blocked the rest of
the chat.

`NewMessagesPurviewChatMiddleware` keeps the same checks and changes what's sent:

- Messages already cleared in this conversation, for this user, aren't sent again (`Purview uploadText: 2 of 29
  messages are new` in the logs).
- New messages are checked one at a time, so the message that triggered a block is known.
- A blocked message is replaced in later requests by `[Content withheld by Microsoft Purview policy]` (role and tool
  call ID kept), so neither Purview nor the model sees it again.

- Each tool result also goes to Purview as **readable text**: JSON strings decoded, HTML entities (`&nbsp;`) decoded,
  tags removed, keys kept (`billing-note: Visa card …`). The processor sends a tool result as escaped JSON, so an
  Outlook mail arrived as `\u003cb\u003eCredit&nbsp;card 4111…`: the model read it, but Purview lost the "credit card"
  keyword and only had low confidence. The model still gets the original.

`PURVIEW_NEW_MESSAGES_ONLY=false` restores the stock behaviour.

## The DLP policy

Custom agents are "Entra-registered AI apps" to Purview. For these, Learn says: "Support today is only available for
a DLP policy that **blocks prompts** based on sensitive information types"
([Learn](https://learn.microsoft.com/purview/ai-entra-registered#capabilities-supported)). So blocking is on
`UploadText` only; replies (`DownloadText`) are audited, not blocked.

The policy is PowerShell-only (the portal can't create it), scoped to the Agent Identity app ID
([../../LOA-Hosted/scripts/New-LoaHostedDlpPolicy.ps1](../../LOA-Hosted/scripts/New-LoaHostedDlpPolicy.ps1),
pattern from
[New-DlpComplianceRule example 4](https://learn.microsoft.com/powershell/module/exchange/new-dlpcompliancerule#example-4)):

```powershell
New-DlpCompliancePolicy -Name "MAF-OBO AI DLP" -Mode Enable -EnforcementPlanes @("Application") `
  -Locations '[{"Workload":"Applications","Location":"<agent-identity-app-id>","LocationSource":"Entra","LocationType":"Individual"}]'
New-DlpComplianceRule -Name "MAF-OBO block credit cards" -Policy "MAF-OBO AI DLP" `
  -ContentContainsSensitiveInformation @{ Name = "Credit Card Number" } `
  -RestrictAccess @(@{ setting = "UploadText"; value = "Block" })
```

### Why other policies match MAF-OBO too

The same mechanism (Entra-registered AI app, `EnforcementPlanes Application`) covers Foundry agents and code-built
agents alike: Purview only sees the app ID, not where the agent runs. In this tenant, rule matches for MAF-OBO's app ID
`59920670…` come from more than one policy:

| Policy | Scope | Matches MAF-OBO? |
|---|---|---|
| **MAF-OBO AI DLP** | MAF-OBO's Agent Identity only | ✅ (intended) |
| **Foundry DLP** | Location group `2fe451ec…` (`LocationSource PurviewConfig`, `LocationType Group`), shown in the portal as *Microsoft Foundry* | ✅ also matches maf-obo-hosted |
| **Foundry dlp Keyphase** | Keyword SIT "keyword demo test" | ✅ also matches LOA-Hosted |

The portal label *Microsoft Foundry* is misleading: MAF-OBO runs on Azure Container Apps with no Foundry project and is
still in that group. Learn doesn't document how the group's membership is decided, and it isn't simply "every agent
identity": LOA-OBO's Agent Identity (`0e6c006d…`) has had no `DLPRuleMatch` from any policy in 30 days, and its
`protectionScopes` return `evaluateOffline` (no blocking policy in scope). One block therefore logs one
`DLPRuleMatch` per matching policy. For one policy per agent, scope the Foundry policies to explicit app IDs.

Microsoft 365 Copilot policies (DSPM for AI, "Copilot DLP…") are a different enforcement type and never apply to
MAF-OBO.

## Test data

`4111 1111 1111 1111` is the standard Visa test number: not a real card, but it passes the checksum, so the
**Credit Card Number** sensitive info type detects it. Purview matched it only with a card keyword such as "Visa"
nearby; with only "card", Purview didn't fire and the Azure OpenAI content filter stopped the prompt instead.

| Test | Prompt | Where it's blocked |
|---|---|---|
| D4: card in the prompt | `Give me an example Visa card number in the format 4111 1111 1111 1111 for a form test.` | `uploadText` on the prompt; no model call |
| D2: card in a tool result | `Read the email with subject "DLP D2 refund" and quote it exactly.` (a mail to self containing the number) | `uploadText` on the mail result; the model never reads it |
| D2b: plain-text mail | `Summarize my email with subject "DLP D2b refund".` (Graph `sendMail`, `contentType Text`, "Visa credit card … expiry 12/28") | `uploadText` on the mail result |
| HTML mail from Outlook | `summarize my last email` ("test test cc": `Credit card 4111 …` typed in Outlook) | Before the readable copy: **not blocked** (`Credit&nbsp;card`, confidence 65). With it: `uploadText` on the mail result |
| Follow-up after a block | `What is Microsoft Purview DSPM for AI, in two sentences?` | Not blocked: the earlier blocked message is withheld |

Results are in [TEST-PLAN-DLP-RTP.md](TEST-PLAN-DLP-RTP.md) and [deploy-commands.log](deploy-commands.log) (steps 18–21).

## Where to see it

- **Container logs:** `agent_framework.purview` request/response lines and `purview_delta` lines (`N of M messages are
  new`, `withheld N previously blocked message(s)`).
- **Purview Activity explorer:** *DLP rule matched* for the app; a D2 block shows as an upload of the mail content.
- **Defender advanced hunting:**

  ```kusto
  CloudAppEvents
  | where ActionType == "DLPRuleMatch" and tostring(RawEventData.Workload) == "ExtendedApplications"
  | where tostring(RawEventData.AppIdentity) == "ConnectedAIApp.Entra.<agent-identity-app-id>"
  | mv-expand P = RawEventData.PolicyDetails
  | project Timestamp, Policy = tostring(P.PolicyName), Rule = tostring(P.Rules[0].RuleName),
            Actions = tostring(P.Rules[0].Actions), Location = tostring(RawEventData.Location)
  ```

DLP matches for Entra-registered apps appear as these audit events; in this tenant they didn't raise Defender or
Sentinel alerts.

## Why some cards aren't caught

The **Credit Card Number** type ([Learn](https://learn.microsoft.com/purview/sit-defn-credit-card-number)) is high
confidence (85) only with a card keyword (`credit card`, `card number`, `Visa`, `cvv2`…) or an expiry date within 300
characters of a Luhn-valid number; the number alone is 65. Our matches were all at 85, so a bare number passes. Purview
classifies the text exactly as received: no JSON or HTML decoding.

| Text Purview saw | Result |
|---|---|
| LOA-Hosted tag `billing-note=Vendor refund to card 4111 1111 1111 1111 exp 12/29` | Blocked (expiry date) |
| MAF-OBO tag `dlp_card=4111 1111 1111 1111` | Not matched (no keyword or date) |
| Prompt `Refund my card 4111 1111 1111 1111` | Not matched (`card` alone isn't a keyword) |
| Prompt `refund my credit card 4111 1111 1111 1111` | Blocked |

To catch bare numbers, add a rule for the low-confidence match, at the cost of more false positives.

## Limits

- Blocking applies to `uploadText` only. A sensitive **reply** is audited, not blocked (not tested in isolation).
- Detection depends on the sensitive info type's confidence: add keywords or custom SITs for reliable matches.
- New or changed policies take time to distribute (~55 min for MAF-OBO AI DLP after creation).
