# Who else does this? Competitor landscape (15 Dec 2026)

Web research for the finale on 17 Dec 2026. It answers three questions: who else solves
Keystone's problem, why use Keystone, and where Keystone is really better (and where it is not).
Most sources are company press releases, product docs or funding news. Their claims are
**vendor-reported**: nobody has tested them independently. "Not found" below means we did not
find it in public docs, not that the product cannot do it.

Earlier passes already cover Trunk Tools, Procore + Datagrid and the hackathon entries Procura
and Leadline ([kaya-track1-research.md](kaya-track1-research.md),
[research-pass-4.md](research-pass-4.md)). This page adds the procurement agents and brings
everything into one comparison.

## The problem, in one line

Big machines (transformers, switchgear) take many months to arrive, and the paperwork before
the factory can start (submittals, order confirmations) lives in email threads that one person
must chase by hand. Trade guides say long-lead tracking still lives across "spreadsheets,
emails, submittal logs, ERP exports, vendor portals and weekly meeting notes"
([Build](https://build.inc/insights/data-center-ofe-tracking-ai)), and that tracking must be tied to
the construction schedule, not only to ship dates.

## Who else is working on it

### 1. Construction platforms with AI agents

| Product | What it does | Gap compared with Keystone |
|---|---|---|
| **Procore + Datagrid** (Procore bought Datagrid in Jan 2026) | Prebuilt agents: deep search, RFI checks, scope checks, audits, daily reports, submittal review. A human consents before an action finalizes. ([Construction Dive](https://www.constructiondive.com/news/procore-acquires-datagrid-vertical-ai-firm/810120/), [ENR](https://www.enr.com/articles/63042-procore-releases-new-ai-agients-after-datagrid-integration)) | Task agents: each does one job and stops. We found no agent that emails suppliers and keeps chasing for weeks. Datagrid's pages describe escalation by updating the submittal log ([Datagrid](https://datagrid.com/guides/ai-agents-submittal-log-schedule)). |
| **Trunk Tools** (Cortex, June 2026) | Agents on a construction knowledge graph: drawing review, RFIs, bid analysis, submittal review. Gilbane is rolling out TrunkSubmittal across 200+ projects; Suffolk signed an enterprise deal. ([AmeriSurv](https://amerisurv.com/2026/06/17/trunk-tools-launches-cortex-to-tackle-constructions-hardest-ai-problem-drawings/), [ENR](https://www.enr.com/articles/61435-gilbane-rolls-out-trunk-tools-ai-agents-on-all-jobsites)) | Reviews documents well; not found chasing suppliers by email over weeks. |
| **Autodesk Forma / Construction Cloud** | Autodesk Assistant searches submittals and RFIs and can summarize overdue submittals. A Submittals Evaluation Agent (beta) checks submittals against the spec and attaches the evidence. ([Autodesk](https://www.autodesk.com/blogs/construction/autodesk-university-2026-forma-product-highlights-across-the-construction-lifecycle/), [Autodesk Assistant](https://www.autodesk.com/blogs/construction/meet-autodesk-assistant-ai-native-intelligence-in-forma/)) | It answers questions and checks content; it does not own the follow-up. |

### 2. Procurement agents that chase suppliers (outside construction)

| Product | What it does | Gap compared with Keystone |
|---|---|---|
| **Microsoft Dynamics 365 supplier communications agent** (production-ready preview) | Finds unconfirmed or late purchase orders and drafts follow-up emails; drafts are the default and a person clicks Send. Reads supplier replies and attachments, pulls out changed dates, prices and quantities, and flags them for the buyer to accept. ([overview](https://learn.microsoft.com/en-us/dynamics365/supply-chain/procurement/procurement-agent-supplier-com-overview), [follow-up](https://learn.microsoft.com/en-us/dynamics365/supply-chain/procurement/procurement-agent-supplier-com-follow-up)) | The closest design to ours, but only inside Dynamics 365 Supply Chain Management, for purchase orders. Its docs say nothing about checking a date word for word in the email, or about bank-change scams. Not built for submittals or a construction schedule. |
| **Didero** ($30M, Feb 2026) | Agents inside email and ERP send RFQs, follow up on supplier confirmations, book freight and write purchase orders back to the ERP, for manufacturers. ([TechCrunch](https://techcrunch.com/2026/02/12/didero-lands-30m-to-put-manufacturing-procurement-on-agentic-autopilot/)) | Manufacturing, not construction. Pitched as "autopilot"; one profile warns autonomous supplier messages can create audit and contract risk ([Sacra](https://sacra.com/c/didero)). |
| **Mandel AI** (YC, $3.9M seed, Mar 2026) | "Never chase suppliers for updates again": agents email suppliers for order updates and keep a self-updating source of truth. ([YC](https://www.ycombinator.com/companies/mandel-ai), [Tech.eu](https://tech.eu/2026/03/25/y-combinator-backed-mandel-ai-raises-3-9m-to-automate-global-supply-chains/)) | Same chasing idea, for manufacturing supply chains; no construction schedule or submittals found. |
| **Spendflo, QAD** | Purchase order acknowledgment agents: match confirmations to orders, list differences; follow-ups go to a buyer ([Spendflo](https://www.spendflo.com/agents/ai-purchase-order-acknowledgment-agent), [QAD](https://www.qad.com/blogs/introducing-the-procurement-champion-for-manufacturing)). | General procurement; not construction. |

### 3. Hackathon entries (Kaya Grand Challenge)

- **Procura** (Track 01) claims the same "0 duplicate sends after forced restarts" and
  exactly-once approvals ([repo](https://github.com/23f1002638/procura)). So "crash-safe" alone
  is not a differentiator; see research-pass-4.
- **Leadline** shows a last safe day to place an order. Keystone's last safe day is for
  submittals; we do not claim it as a first.

### 4. Kaya itself

Kaya's Amber is "a domain-trained AI knowledge worker" that reads project documents into one
project graph ([PR Newswire](https://prnewswire.com/news-releases/kaya-ai-launches-with-5-3m-pre-seed-to-transform-data-center-and-mission-critical-project-supply-chains-with-ai-302356728.html)).
Keystone is not a rival to Amber: it is the long-running job owner Amber can hand work to
over MCP.

## Why this matters now: scam emails aimed at AI agents

Security writers now describe attackers hiding instructions in invoices so an AI assistant
swaps in the attacker's bank account; the permission check passes because the agent is
allowed to edit bank details ([Eftsure](https://www.eftsure.com/blog/industry-news/can-your-ai-agents-be-manipulated-into-sending-money-to-the-wrong-place/),
[A2AS paper](https://arxiv.org/pdf/2510.13825)). The advice is to treat outside documents as
untrusted and to confirm any bank change out of band. Keystone does both: a reading model with
no tools, and a "bank details changed" email freezes the supplier and asks a human to call
the contact already on file.

## Comparison

| | Keystone | Procore + Datagrid | Trunk Tools | Didero, Mandel | Microsoft D365 agent |
|---|---|---|---|---|---|
| Chases suppliers by email for weeks | Yes | Not found | Not found | Yes | Yes |
| Built for submittals and the construction schedule | Yes | Yes | Yes | No (manufacturing) | No (ERP orders) |
| Keeps a date only if it is word for word in the email | Yes | Not found | Not found | Not found | Not found |
| Freezes on "our bank details changed" | Yes | Not found | Not found | Not found | Not found |
| A human approves every outside email | Yes | Yes (consent) | Not found | Not found | Default (drafts) |
| Real customers and live integrations | **Not yet** | Yes | Yes | Yes | Yes |

## So what makes Keystone better, honestly

1. **It joins two worlds.** Construction tools review documents but do not chase; procurement
   agents chase but do not know submittals or the construction schedule. Keystone chases
   submittals against the schedule and says which delay hurts (slip impact, last safe day).
2. **Hard to fool, with proof.** A date counts only if it is copied word for word from the
   email; scam emails freeze the supplier; every report line names its source, and
   `keystone receipt` re-checks a finished job without trusting the agent. We did not find
   these checks in the public docs of the products above.
3. **Human in charge by design.** Every email leaving the company waits for a yes, tied to a
   hash of the exact text. Didero and Mandel pitch autopilot.
4. **Plugs into Kaya, does not replace anything.** Amber calls it over MCP; customers keep
   Procore or Autodesk.

Where they beat us: they have paying customers, real Procore/ERP/email connections and
funding. Keystone runs on a simulated project. That is why the next step is a pilot on one
real project.
