# Scoped Multi-Agent Bug Bounty Automation

Self-hosted MVP that turns an authorized HackerOne, Bugcrowd, or Intigriti program URL—or an explicitly allowlisted, user-owned lab URL—into scoped recon/testing, independently validated findings, platform-oriented draft reports, and a Telegram approval gate.

**Use it only on programs whose current policy explicitly permits your automated testing.** Sending `/dispatch` is the operator's explicit confirmation that the policy was reviewed. The default outbound limit is one request/second per agent role and host.

## Architecture

```text
Telegram <──> telegram-poller ──> n8n A: intake + single Telegram ingress
                ├──────────────> n8n B: planner + sequential specialist dispatch
                │                    └───────> n8n C: independent validation
                │                                  └─> n8n D: report + approval
                └──────────────> n8n D: approve/reject callback
                                              │
                                              └─> submission adapter on Approve only

n8n ──control──> MCP gateway ──role-isolated networks──> 7 Hermes Agent containers
                      │                                      │
                      ├─ scoped HTTP / recon / Playwright     └─ NIM-only proxy ──> NVIDIA
                      ├─ evidence volume
                      └─ Postgres: runs, findings, validation, reports, approvals
```

Each agent runs the official `nousresearch/hermes-agent` runtime with its own role prompt and NVIDIA key. Agents have **no direct Internet network**. Only the gateway can test targets, and every tool call is checked against the run's scope and state. The lateral agent has no testing tools; its NIM proxy route sets temperature `0.9`, while validation uses `0.0`.

### Security gates

- Scope files are read-only in agent containers; exclusions win over inclusions.
- HTTP redirects are returned, never followed automatically. Browser requests, including subresources, are scope-checked.
- Only `recon`, `webapp`, `browser`, and `validator` receive MCP tools, according to role.
- Test accounts stay in n8n's encrypted credential vault until dispatch. The gateway receives an encoded header directly from that credential, keeps accounts in memory for two hours, and substitutes them only inside Playwright fill actions. They are not placed in prompts or stored in Postgres.
- The web-app agent has `tempmail_create` and `tempmail_read` for disposable mail.tm registration inboxes. Mailbox passwords/API tokens remain in gateway memory, message bodies are untrusted, attachments are not downloaded, and target links still require scope approval.
- A candidate becomes `validated` only when a fresh validator context independently reproduces it and scores it at least `0.85`. Otherwise it becomes `needs_review` and cannot enter a report.
- Reporting selects `validated` rows in SQL. Approval requires the originating Telegram chat, run state, one-time callback challenge, and validated reports. Submission also rechecks the database approval state and claims the run atomically to prevent double-clicks.
- NVIDIA, gateway, database, and n8n secrets come from the uncommitted `.env`; platform and test-account secrets use n8n credentials.

## Prerequisites

- Docker Engine with Compose v2 and enough disk/RAM for the Hermes, Playwright, recon, n8n, and Postgres images.
- Seven NVIDIA NIM API keys (key isolation is recommended) and a NIM model with at least a 64K context.
- A Telegram bot token and the numeric chat ID allowed to operate the platform.
- Platform API credentials appropriate to your researcher account.

## Setup

1. Create local secrets and fill in the blanks:

   ```bash
   python3 scripts/bootstrap.py
   $EDITOR .env
   ```

   The script refuses to overwrite an existing `.env`. Set every `NVIDIA_API_KEY_*`, `TELEGRAM_ALLOWED_CHAT_IDS`, `TELEGRAM_BOT_TOKEN`, and `SECURITY_CONTACT`. `TELEGRAM_POLL_SECRET` is generated automatically. Do not commit `.env`.

2. Build and start:

   ```bash
   docker compose build
   docker compose up -d
   docker compose ps
   ```

   n8n listens on `0.0.0.0:5678`. Open `http://HOST_LAN_IP:5678` on a trusted LAN and create the n8n owner account on first login. Do not port-forward this HTTP interface to the Internet.

3. Create the n8n credentials below, then import all four files in `n8n/workflows/`. The exports intentionally contain `SET_IN_N8N` credential placeholders: reselect the named credential on each credential-bearing node after import.

### n8n credentials

| Credential name | Type | Value |
|---|---|---|
| `Telegram Bot` | Telegram API | Bot token from BotFather |
| `Telegram Poll Webhook` | HTTP Header Auth | Header name `X-Telegram-Poll-Key`; value is `TELEGRAM_POLL_SECRET` from `.env` |
| `HackerOne Platform API` | HTTP Custom Auth | See HackerOne JSON below |
| `Bugcrowd Platform API` | HTTP Custom Auth | See Bugcrowd JSON below |
| `Intigriti Platform API` | HTTP Custom Auth | See Intigriti JSON below |
| `Test Account Vault` | HTTP Custom Auth | See account JSON below |

HackerOne uses HTTP Basic with `API_USERNAME:API_TOKEN` encoded in Base64:

```json
{"headers":{"X-Platform-Authorization":"Basic BASE64_USERNAME_COLON_TOKEN"}}
```

Intigriti uses its external researcher API token:

```json
{"headers":{"X-Platform-Authorization":"Bearer INTIGRITI_TOKEN"}}
```

For a **public** Bugcrowd brief that needs no authorization, use:

```json
{"headers":{"X-Platform-Authorization":"none"}}
```

If your Bugcrowd account has an Authorization-based API credential, replace `none` with its complete header value. Private briefs that require browser SSO/session cookies are not supported by this MVP's intake adapter.

Generate the two-account vault value interactively (nothing is taken from shell arguments or saved by the script):

```bash
python3 scripts/encode_accounts.py
```

Paste its output into this n8n Custom Auth JSON:

```json
{"headers":{"X-Test-Accounts":"BASE64URL_OUTPUT_FROM_SCRIPT"}}
```

Do not send this value or either password to Telegram. Workflow A deliberately asks you to place accounts in the vault rather than accepting passwords through Telegram execution data.

4. Activate the workflows in this order so downstream webhooks exist before intake:

   - `Bug Bounty D — Reporting and Human Approval`
   - `Bug Bounty C — Collection and Validation Gate`
   - `Bug Bounty B — Dispatch`
   - `Bug Bounty A — Intake`

   The `telegram-poller` service handles Bot API `getUpdates` with a persistent offset and forwards updates to Workflow A through a header-authenticated internal webhook. No public callback URL is required. Workflow A routes dispatch and approval to the other workflows through internal n8n webhooks.

## Owned lab targets

Set `LAB_TARGET_HOSTS` to a comma-separated list of exact hostnames for lab instances you own, then recreate `n8n` and `mcp-gateway`. Do not use wildcards: each hostname authorizes only that host on its default HTTP(S) ports. Apply `db/migrations/002_lab_platform.sql` to an existing database before using the `lab` platform.

Use `/target https://LAB_HOST/path` as usual. Lab intake does not call a bounty-platform API, the two-account vault is still required, and report approval produces a completion receipt only—external submission is always disabled for lab runs.

## Add and run a target

1. Verify the current program policy, scope, automation restrictions, and permitted request rate.
2. In the allowlisted Telegram chat, send `/help` to verify connectivity, then:

   ```text
   /target https://hackerone.com/PROGRAM_HANDLE
   ```

   Bugcrowd engagement URLs and Intigriti researcher program URLs are also accepted.
3. Review `runtime/scope/RUN_ID.json` on the host and the returned asset count. Remove nothing from this file to expand authority: create a fresh run after updating scope at the platform instead.
4. Put the program's two test accounts in `Test Account Vault`.
5. Confirm that automation is permitted and start:

   ```text
   /dispatch RUN_ID
   ```

   The planner runs first; recon, web-app, and browser specialists then execute sequentially to avoid upstream model-provider contention. The lateral agent reviews collected evidence, and every candidate is independently validated.
6. Review each Telegram draft. `Approve` submits only validated drafts; `Reject` stops the run and records rejection feedback in the audit log. Long Telegram messages are truncated, but the complete reporter response is preserved in the n8n execution and Postgres `findings.report` JSON.

If a credential grant expires during intake, planning, or validation, send `/dispatch RUN_ID` again to renew it. A gateway restart during active specialist execution requires a fresh run.

## Platform API behavior

| Platform | Scope intake | Submission after approval |
|---|---|---|
| HackerOne | Hacker structured-scope API with pagination | Creates a **report intent** through `/v1/hackers/report_intents`; complete any platform-required fields in the UI |
| Bugcrowd | Public React brief or older `target_groups` format | Requires `BUGCROWD_SUBMISSION_URL` for an API enabled on your account; there is no assumed universal researcher submission endpoint |
| Intigriti | External researcher v1 program/domain API | Uses the configured `INTIGRITI_SUBMISSION_URL`, or the default external researcher submissions path; verify your account's current API schema before enabling |

Taxonomy values are not invented. The reporter emits known weakness/VRT identifiers when confident and otherwise leaves them `null` for manual selection. Test all submission mappings in a platform-approved sandbox before using them on a live report.

## Operations and troubleshooting

```bash
# Static checks
.venv/bin/python -m unittest discover -s tests -v
python3 -m compileall -q agents gateway nim_proxy scripts tests
docker compose config --quiet

# Logs (credentials are intentionally excluded from application request logs)
docker compose logs -f mcp-gateway
docker compose logs -f n8n

# Inspect run/finding state
docker compose exec postgres psql -U bounty -d bounty \
  -c "SELECT id,status,platform FROM runs ORDER BY created_at DESC LIMIT 10;"
docker compose exec postgres psql -U bounty -d bounty \
  -c "SELECT id,status,confidence,title FROM findings ORDER BY created_at;"

# Inspect evidence inside the gateway
docker compose exec mcp-gateway ls -R /evidence
```

Recon binaries (`subfinder`, `amass`, `httpx`, and `bbscope`) are installed in the gateway. `bbscope` is available for operator-assisted cross-checks; the run's read-only scope file remains authoritative. Built-in Hermes terminal, file, web, browser, memory, delegation, cron, and skills toolsets are disabled so they cannot bypass the scoped MCP tools.

For production hardening, pin the Hermes image and Go recon tools to reviewed digests/versions (the initial Dockerfiles use upstream latest tags), back up Postgres/evidence, and place an egress L7 allowlist in front of Playwright. Browser service workers and page-created WebSocket/WebTransport/EventSource channels are disabled, but an egress allowlist provides a stronger independent layer.

## Layout

- `docker-compose.yml` — Postgres, n8n, gateway, NIM proxy, and seven isolated agents
- `agents/prompts/` — one system prompt per role, including Planner
- `agents/adapter.py` — authenticated headless Hermes HTTP adapter
- `telegram_poller/` — token-isolated Telegram polling and update forwarding
- `gateway/` — MCP tools, scope enforcement, mail.tm inboxes, platform adapters, persistence, validation and approval gates
- `n8n/workflows/` — A intake, B dispatch, C validation, D reporting/approval exports
- `db/init.sql` — findings, evidence, run state, and audit schema
- `tests/` — scope, gate, adapter, and workflow structural tests
