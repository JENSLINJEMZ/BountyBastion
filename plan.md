# PROJECT: Multi-Agent Bug Bounty Automation Platform

## OBJECTIVE
Build a self-hosted automation platform that takes a bug bounty program URL
(HackerOne, Bugcrowd, Intigriti) as input, performs scoped recon and testing
via a fleet of specialized AI agents running in Docker, validates findings
before they reach a human, and produces platform-formatted draft reports.

## HIGH-LEVEL FLOW
1. User submits target program URL via Telegram bot
2. n8n pulls program scope via platform API (HackerOne/Bugcrowd API)
3. n8n requests 2 test account credentials from user, stores in n8n
   credential vault (never in plaintext in agent prompts/logs)
4. Planner agent breaks scope into workstreams and assigns to specialist
   agents
5. Specialist agents run in parallel inside isolated Docker containers,
   write findings + raw evidence (request/response pairs, screenshots) to
   a shared Postgres/SQLite store
6. A dedicated Validator agent independently re-tests every finding and
   scores it 0.0-1.0 confidence
7. Findings below a confidence threshold (default 0.85) are discarded or
   flagged "needs manual review" — NEVER auto-submitted
8. Reporter agent formats validated findings per platform taxonomy
   (HackerOne weakness IDs / Bugcrowd VRT)
9. Telegram bot sends the user the draft report for final approval
10. Only on explicit user approval does anything get submitted to the
    bounty platform

## COMPONENTS TO BUILD

### 1. docker-compose.yml
- One container per agent role (see Agent Roles below)
- Each container: Hermes-Agent runtime + its own NVIDIA NIM API key via
  env var, isolated network namespace, resource limits (cpu/mem caps)
- Shared volume for evidence artifacts, read-only mount for the target
  scope file so agents can't silently test out-of-scope assets
- A Postgres (or SQLite for lighter setups) service for findings + state
- An MCP gateway container exposing the tools each agent needs (browser
  MCP, recon tool MCP, etc.)

### 2. Agent Roles (write one system prompt per role)
- **Recon Agent**: subdomain enum, tech fingerprinting, asset discovery.
  Tools: subfinder, httpx, amass, bbscope. Output: structured asset list.
- **Web-App Agent**: in-scope web vulnerability testing. Incorporate the
  Claude-BugHunter methodology/playbooks as its testing checklist.
- **Lateral/Creative Agent**: business-logic and chained-vulnerability
  reasoning over findings the other agents surface. Higher temperature,
  broader context window, no direct tool execution — reasons over
  evidence other agents collected.
- **Browser Agent**: authenticated-flow testing via Browser MCP, using
  the test account credentials pulled from the n8n vault.
- **Validator Agent**: adversarial to the other agents — its only job is
  to try to disprove each finding and assign a confidence score. Runs in
  a separate context so it isn't anchored by the finder's reasoning.
- **Reporter Agent**: takes validated findings only, maps them to each
  platform's required report schema, drafts PoC write-ups.

### 3. n8n Workflows
- **Workflow A — Intake**: Telegram trigger → parse program URL → call
  platform API for scope → store scope as the shared read-only file →
  prompt user for test account creds → store in n8n credentials.
- **Workflow B — Dispatch**: Planner node (LLM call) splits scope into
  workstreams → HTTP/webhook calls to each agent container with its
  assigned workstream + scope file path.
- **Workflow C — Collection & Validation Gate**: polls/receives agent
  findings → routes each to the Validator agent → branches on confidence
  score (>=0.85 continue, <0.85 tag "needs review" and stop).
- **Workflow D — Reporting & Approval**: validated findings → Reporter
  agent → Telegram message with draft report + Approve/Reject buttons →
  on Approve, call platform submission API; on Reject, log feedback for
  the next run.

### 4. Credential & Scope Safety
- Store NVIDIA API keys and platform credentials in n8n's credential
  store or a secrets manager — never in agent system prompts or
  committed files.
- Hard-code the in-scope asset list as a read-only mount agents cannot
  write to or override via prompt injection from fetched web content.
- Rate-limit outbound requests per agent to stay under each platform's
  automated-testing rules (check each program's policy for automation
  restrictions before pointing this at it).

### 5. Deliverables
- Working docker-compose.yml with all agent containers + MCP gateway
- n8n workflow exports (JSON) for the 4 workflows above
- Agent system prompts as separate markdown files per role
- A README covering setup, API key placement, and how to add a new
  bounty program as a target

## CONSTRAINTS
- Every finding must pass the Validator agent before being shown as
  "confirmed" anywhere in the UI or Telegram output.
- Nothing is submitted to a bounty platform without explicit human
  approval via the Telegram Approve step.
- Agents must not test anything outside the scope file provided at
  dispatch time, even if they discover related assets during recon.
