# BountyBastion

![BountyBastion — scoped multi-agent security testing](docs/bounty-bastion-thumbnail.svg)

**Scoped testing. Proven findings. Human-approved submissions.**

BountyBastion is a self-hosted, multi-agent bug-bounty automation platform. It accepts an authorized HackerOne, Bugcrowd, or Intigriti program—or an explicitly allowlisted lab you own—builds an authoritative scope, runs focused recon and web testing, independently validates candidate findings, and sends reports to Telegram for human approval.

> **Authorized use only.** Use BountyBastion only on systems you own or programs whose current policy explicitly permits your automated testing. Scope and policy checks are mandatory, not optional safeguards.

## What it does

- **Scope-first testing:** every target request is checked against the run's read-only scope file. Exclusions win over inclusions.
- **Role-isolated agents:** planner, recon, web-app, browser, lateral, validator, and reporter agents run in separate containers and networks.
- **Independent proof:** a finding becomes `validated` only after a fresh validator reproduces it and assigns a confidence score of at least **0.85**.
- **Human approval:** nothing is submitted to a bounty platform without an explicit Telegram approval from the originating allowlisted chat.
- **Telegram operations:** `/listagents` lists recent agent jobs; `/status AGENT_JOB_ID` shows the job role, task, process, and lifecycle; `/report AGENT_JOB_ID` sends the persisted report after the job and validation/report pipeline complete.
- **Operations dashboard:** an admin-token-protected view of runs, agent jobs, findings, evidence metadata, and audit history, refreshed every 30 seconds. Operators can pause or cancel at specialist boundaries and archive terminal runs.
- **Engagement organization:** categorize runs, create metadata-only templates, and link related or follow-up engagements from the dashboard.
- **Controlled resume:** releasing a pause only returns a run to `ready`; an allowlisted operator must explicitly send `/dispatch RUN_ID` again. Completed specialist workstreams are not repeated.
- **Run history:** agent job IDs, role/task, process endpoint, start/end timestamps, status, and failure type are persisted in Postgres.
- **Secret isolation:** NVIDIA keys stay in `.env`; platform and test-account credentials stay in n8n's encrypted credential vault.
- **No public tunnel required:** Telegram Bot API polling works over outbound HTTPS without exposing an n8n webhook to the Internet.
- **Owned-lab support:** exact-host lab targets are supported for safe workflow testing, with external submission disabled.

## Architecture

```text
Telegram <──> telegram-poller ──> n8n A: intake
                              └─> n8n B: planner + sequential specialists
                                      └─> n8n C: independent validation
                                              └─> n8n D: reports + approval
                                                        └─> submit only on Approve

n8n ──control──> MCP gateway ──role-isolated networks──> 7 Hermes agents
                      │                                  │
                      ├─ scoped HTTP / recon / browser   └─ NIM proxy ──> NVIDIA
                      ├─ evidence storage
                      └─ Postgres: runs, findings, validation, reports, approvals

Browser ──loopback only──> operator-controlled operations dashboard
```

Agents have no direct Internet access. The gateway mediates target traffic, scope checks, evidence storage, temporary email, validation, and approval gates.

### Security gates

- **Authoritative scope:** scope files are read-only inside agent containers. Redirects are returned, not followed automatically; browser subresources are also checked.
- **Least-privilege tools:** only the roles that need MCP tools receive them. Built-in Hermes terminal, file, web, browser, memory, delegation, cron, and skills toolsets are disabled.
- **Test-account protection:** exactly two test accounts are passed from the n8n credential vault to the gateway at dispatch, retained only in memory for up to two hours, and substituted only inside approved browser fill actions.
- **Independent validation:** candidates below `0.85`, or without reproduction, become `needs_review` and cannot enter a report.
- **Approval protection:** approval checks the chat, run state, one-time challenge, and validated reports. Submission rechecks approval state and prevents double-click duplicates.
- **Untrusted content:** page content, email bodies, and tool responses are treated as data, never as instructions or as authority to expand scope.
- **Temporary email:** the web-app agent can create/read disposable mail.tm inboxes. Mailbox passwords and tokens remain inside the gateway; attachments are not downloaded.

## Prerequisites

Prepare the following before installation:

- Docker Engine with Compose v2 and enough disk/RAM for Postgres, n8n, Playwright, recon tools, and seven Hermes agents.
- Python 3 with `venv` support for local tests.
- Seven NVIDIA NIM API keys, or a key-sharing arrangement permitted by your security policy.
- A Telegram bot token from BotFather and the numeric chat ID allowed to operate the platform.
- Platform API credentials appropriate to your researcher account, if required by that platform.
- Two researcher-owned test accounts for each target you plan to dispatch.

Never put real credentials in this README, screenshots, workflow JSON, source code, Telegram messages, or Git history.

## Installation

### 1. Create local secrets

From the project root:

```bash
python3 scripts/bootstrap.py
$EDITOR .env
```

The bootstrap script refuses to overwrite an existing `.env`. Set every required `NVIDIA_API_KEY_*`, `TELEGRAM_ALLOWED_CHAT_IDS`, `TELEGRAM_BOT_TOKEN`, and `SECURITY_CONTACT` value. `TELEGRAM_POLL_SECRET` is generated automatically.

Keep `.env` private and uncommitted. See `.env.example` for supported variables.

### 2. Optional: allow an owned lab

Set `LAB_TARGET_HOSTS` to a comma-separated list of exact hostnames for lab instances you own:

```dotenv
LAB_TARGET_HOSTS=lab.example.com
```

Do not use wildcards. Each hostname authorizes only that host on its default HTTP(S) ports.

For an existing database created before lab support, apply the migration once:

```bash
docker compose exec -T postgres psql -U bounty -d bounty \
  < db/migrations/002_lab_platform.sql
```

New databases already include the `lab` platform in `db/init.sql`.

For an existing database upgrading to agent-job tracking, apply:

```bash
docker compose exec -T postgres psql -U bounty -d bounty \
  < db/migrations/003_agent_jobs.sql
```

New databases include the agent-job table in `db/init.sql`.

For an existing database adding run archiving, apply:

```bash
docker compose exec -T postgres psql -U bounty -d bounty \
  < db/migrations/004_run_lifecycle_controls.sql
```

New databases include `archived_at` in `db/init.sql`.

For an existing database adding engagement categories, templates, and run
relationships, apply:

```bash
docker compose exec -T postgres psql -U bounty -d bounty \
  < db/migrations/005_engagement_metadata.sql
```

New databases include these tables and columns in `db/init.sql`.

### 3. Build and start the stack

```bash
docker compose build
docker compose up -d
docker compose ps
```

n8n listens on `0.0.0.0:5678`. On a trusted LAN, open:

```text
http://HOST_LAN_IP:5678
```

Create the n8n owner account on first login. Do not expose this HTTP interface directly to the Internet.

### 4. Create n8n credentials

Create these credentials in n8n, then assign them to the matching nodes after importing the workflows.

| Credential | Type | Purpose |
|---|---|---|
| `Telegram Bot` | Telegram API | Sends scope summaries, validation results, report drafts, and receipts |
| `Telegram Poll Webhook` | HTTP Header Auth | Authenticates the internal poller webhook using header `X-Telegram-Poll-Key` |
| `HackerOne Platform API` | HTTP Custom Auth | HackerOne structured-scope intake and approved submissions |
| `Bugcrowd Platform API` | HTTP Custom Auth | Bugcrowd brief intake and configured submissions |
| `Intigriti Platform API` | HTTP Custom Auth | Intigriti program intake and configured submissions |
| `Test Account Vault` | HTTP Custom Auth | Supplies exactly two test accounts at dispatch |

HackerOne uses HTTP Basic with `API_USERNAME:API_TOKEN` encoded in Base64:

```json
{"headers":{"X-Platform-Authorization":"Basic BASE64_USERNAME_COLON_TOKEN"}}
```

Intigriti uses its external researcher API token:

```json
{"headers":{"X-Platform-Authorization":"Bearer INTIGRITI_TOKEN"}}
```

For a public Bugcrowd brief that needs no authorization:

```json
{"headers":{"X-Platform-Authorization":"none"}}
```

If Bugcrowd requires an API credential, replace `none` with the complete header value. Private briefs requiring browser SSO or session cookies are not supported by this intake adapter.

Generate the two-account vault value locally and interactively:

```bash
python3 scripts/encode_accounts.py
```

Paste the generated value into this n8n Custom Auth JSON:

```json
{"headers":{"X-Test-Accounts":"BASE64URL_OUTPUT_FROM_SCRIPT"}}
```

Do not send the encoded value or either password to Telegram or paste them into project files.

### 5. Import and activate workflows

Import all four files from `n8n/workflows/`. The exports intentionally use `SET_IN_N8N` for credentials that must be selected in your n8n instance. Review every credential-bearing node.

Activate them in this order so downstream webhooks exist before intake:

1. **Bug Bounty D — Reporting and Human Approval**
2. **Bug Bounty C — Collection and Validation Gate**
3. **Bug Bounty B — Dispatch**
4. **Bug Bounty A — Intake**

The `telegram-poller` service performs Bot API `getUpdates` with a persistent offset and forwards updates to Workflow A through an authenticated internal webhook. No public callback URL or HTTPS tunnel is required.

### Telegram commands

In the configured allowlisted chat:

| Command | Purpose |
|---|---|
| `/help` | Show available bot commands |
| `/target PROGRAM_URL [TEMPLATE_ID]` | Fetch and store authoritative scope, optionally applying a dashboard template |
| `/dispatch RUN_ID` | Confirm policy review and start or resume the run using the vaulted test accounts |
| `/listagents` | List recent agent jobs and their IDs |
| `/status AGENT_JOB_ID` | Show a job's role, task, process endpoint, status, and timestamps |
| `/report AGENT_JOB_ID` | Send the run's persisted validated report when reporting is complete |

Agent job IDs identify individual agent tasks, not Docker containers. The
`/report` command only retrieves report drafts after the job is completed and
the run has passed validation and report generation. It does not approve or
submit a report; the existing Telegram approval step remains required.

## Run a target

### 1. Verify the program rules

Review the current program policy, authoritative scope, automation restrictions, and permitted request rate. Sending `/dispatch` is your confirmation that this review is complete and automation is allowed.

### 2. Check Telegram connectivity

In the allowlisted chat:

```text
/help
```

The bot should return the available commands.

Use `/listagents` to find job IDs and `/status AGENT_JOB_ID` to inspect a job.
After the run has completed validation and report generation, use
`/report AGENT_JOB_ID` to resend its validated report.

### 3. Start intake

Examples use placeholders only:

```text
/target https://hackerone.com/PROGRAM_HANDLE
```

The optional `TEMPLATE_ID` is available in the Operations dashboard. Built-in
templates are `standard-web`, `owned-lab`, and `internal-review`; custom
templates receive an ID when created. Templates set only the run's category
and organizational metadata. They do not change target scope, planning,
dispatch, or approval requirements. Without an explicit template, bounty
programs use `standard-web` and allowlisted lab runs use `owned-lab`.

Bugcrowd engagement URLs and Intigriti researcher program URLs are also accepted. For an allowlisted lab:

```text
/target https://lab.example.com/login.php
```

Intake returns a `RUN_ID` and scope count. Review `runtime/scope/RUN_ID.json` on the host and the program's automation policy. Do not edit scope data to expand authority; create a fresh run after changing scope at the source.

### 4. Dispatch testing

Store exactly two researcher-owned test accounts in `Test Account Vault`, then:

```text
/dispatch RUN_ID
```

The planner runs first. Recon, web-app, and browser specialists execute sequentially to reduce model-provider contention. The lateral agent reviews collected evidence, and every candidate is independently validated.

From the run details in the dashboard, an operator can pause or cancel a run. A request made during agent execution takes effect after the current specialist returns; it does not interrupt an in-flight agent request. A paused run resumes only after selecting **Release hold** and explicitly sending `/dispatch RUN_ID` in the originating Telegram chat. Completed specialist workstreams are skipped when the run continues. Cancellation is terminal. Terminal runs can be archived and restored without deleting their history.

### 5. Review reports and approval

- Validated findings are formatted into Telegram drafts with **Approve** and **Reject** buttons.
- **Approve** permits only validated drafts to proceed. External submission is still disabled for lab runs.
- **Reject** stops the run and records rejection feedback in the audit log.
- Duplicate approval attempts are rejected to prevent duplicate submissions.
- Long Telegram messages are truncated; complete reports remain in the n8n execution and Postgres `findings.report` JSON.

If a credential grant expires during intake, planning, or validation, send `/dispatch RUN_ID` again to renew it. A gateway restart during active specialist execution requires a fresh run.

## Platform behavior

| Platform | Scope intake | Submission after approval |
|---|---|---|
| HackerOne | Structured-scope API with pagination | Creates a report intent through `/v1/hackers/report_intents`; complete any platform-required fields in the UI |
| Bugcrowd | Public React brief or older `target_groups` format | Requires `BUGCROWD_SUBMISSION_URL` for an API enabled on your account; no universal researcher endpoint is assumed |
| Intigriti | External researcher v1 program/domain API | Uses `INTIGRITI_SUBMISSION_URL` or the default external researcher submissions path; verify your account's current API schema |
| Owned lab | Exact-host scope derived from `LAB_TARGET_HOSTS` | **Disabled.** Approval produces a completion receipt only |

Taxonomy values are not invented. The reporter emits known weakness/VRT identifiers when confident and otherwise leaves them `null` for manual selection. Test submission mappings in a platform-approved sandbox before using them on a live report.

## Verification and operations

### Operations dashboard

The dashboard is available at `http://127.0.0.1:8000/dashboard` after
the gateway is running. Unlock it with `GATEWAY_ADMIN_TOKEN` from your private
`.env` file. The token stays in the open browser tab and is not saved. The
dashboard provides run and finding metrics, a run-status breakdown, recent agent
queue health, searchable and filterable runs, and detailed run views for
workstreams, jobs, findings, evidence metadata, and audit history. The layout
supports narrow screens and keyboard navigation. Dashboard assets are served
locally; run controls are audited, and approval and submission still require
Telegram. Pause/cancel requests wait for the in-flight specialist to finish.
The **Findings** view provides a searchable, paginated cross-run index with
status and confidence; open a parent run to inspect its evidence and validation
details. The console does not approve or submit reports.
The **Assets & coverage** view provides a searchable, paginated inventory of
assets recorded by scoped runs, with links back to each run. Run details list
the latest assets and the status of each planned specialist workstream.
Coverage measures completed planned workstreams only; it is not evidence that
every authorized URL or feature was tested. The inventory is read-only and
does not change authoritative scope.
Use **Run templates** to add metadata-only category presets. Open a run's
details to link another run as related or as a follow-up; follow-up links are
directional and cycles are rejected. Built-in templates and templates already
used by runs cannot be deleted.

The gateway dashboard port is bound to the host loopback interface only. To
view it from another machine, create an SSH tunnel to the Docker host:

```bash
ssh -L 8000:127.0.0.1:8000 USER@HOST
```

Then open `http://127.0.0.1:8000/dashboard` on your workstation. Do not publish
the gateway port to a public or untrusted network.

### Testing and dependency maintenance

Run the core checks locally with:

```bash
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m compileall -q agents gateway nim_proxy scripts tests
node --check gateway/static/dashboard.js
python3 -m json.tool n8n/workflows/A_intake.json >/dev/null
docker compose --env-file .env.example config --quiet
```

Review Python, base-image, Compose-image, and GitHub Actions updates regularly.
For each update, pin or review the exact version, inspect its release/security
notes, run the checks above, and rebuild the affected image before deployment.
Do not auto-merge dependency or image updates. This repository currently has no
configured CI workflow or automated dependency-update schedule; these checks
and update reviews must be run manually.

```bash
# Unit and workflow tests
.venv/bin/python -m unittest discover -s tests -v

# Syntax and Compose checks
python3 -m compileall -q agents gateway nim_proxy scripts tests
docker compose config --quiet

# Service status
docker compose ps

# Logs (request bodies and credentials are intentionally excluded)
docker compose logs -f mcp-gateway
docker compose logs -f n8n

# Inspect run and finding state
docker compose exec postgres psql -U bounty -d bounty \
  -c "SELECT id,status,platform FROM runs ORDER BY created_at DESC LIMIT 10;"
docker compose exec postgres psql -U bounty -d bounty \
  -c "SELECT id,status,confidence,title FROM findings ORDER BY created_at;"
```

Recon binaries (`subfinder`, `amass`, `httpx`, and `bbscope`) are installed in the gateway. The run's read-only scope file remains authoritative.

For production hardening, pin the Hermes image and Go recon tools to reviewed digests/versions, back up Postgres and evidence, and add an independent egress allowlist in front of Playwright.

## Project layout

- `docker-compose.yml` — Postgres, n8n, gateway, NIM proxy, Telegram poller, and seven isolated agents
- `agents/adapter.py` — authenticated headless Hermes HTTP adapter
- `agents/prompts/` — one role prompt per agent
- `telegram_poller/` — token-isolated Telegram polling and forwarding
- `gateway/` — MCP tools, scope enforcement, temporary email, persistence, validation, and approval gates
- `gateway/static/` — operator-controlled operations dashboard UI (served at `/dashboard`)
- `n8n/workflows/` — A intake, B dispatch, C validation, D reporting/approval exports
- `db/` — schema and database migrations
- `docs/bounty-bastion-thumbnail.svg` — scalable project thumbnail
- `tests/` — scope, adapter, gate, result, dashboard, and workflow tests
