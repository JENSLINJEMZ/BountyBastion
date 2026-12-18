from __future__ import annotations

import asyncio
import base64
import hmac
import json
import os
import re
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from psycopg.types.json import Jsonb
from starlette.staticfiles import StaticFiles

import database as db
import tools
from gates import approval_allowed, validation_status
from platforms import PlatformError, fetch_scope, submit_report
from scope import Scope, ScopeError

ADMIN_TOKEN = os.environ["GATEWAY_ADMIN_TOKEN"]
DISPATCH_TOKEN = os.environ["AGENT_DISPATCH_TOKEN"]
THRESHOLD = max(0.85, float(os.environ.get("VALIDATION_THRESHOLD", "0.85")))
RUN_CATEGORIES = {"bug_bounty", "owned_lab", "internal_review"}
FINDING_STATUSES = {"pending", "validated", "needs_review"}


@asynccontextmanager
async def lifespan(_):
    async with tools.mcp.session_manager.run():
        try:
            yield
        finally:
            await tools.mailtm.close()


app = FastAPI(title="Scoped Bug Bounty Gateway", lifespan=lifespan)
app.mount("/mcp", tools.mcp.streamable_http_app())
STATIC_DIR = Path(__file__).parent / "static"
app.mount("/dashboard-assets", StaticFiles(directory=STATIC_DIR), name="dashboard-assets")
app.add_middleware(tools.MCPAuthMiddleware)

def admin(request: Request):
    expected = f"Bearer {ADMIN_TOKEN}"
    if not hmac.compare_digest(request.headers.get("Authorization", ""), expected):
        raise HTTPException(401, "unauthorized")


def agent_role(request: Request) -> str:
    token = request.headers.get("Authorization", "").removeprefix("Bearer ")
    role = tools.ROLE_TOKENS.get(token)
    if not role:
        raise HTTPException(401, "unauthorized")
    return role


def run_or_404(run_id: str) -> dict:
    if not re.fullmatch(r"[0-9a-f-]{36}", run_id):
        raise HTTPException(404, "run not found")
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    return run


def scope_json(run: dict) -> dict:
    return json.loads(Path(run["scope_path"]).read_text())


def write_scope(run_id: str, parsed: dict, rules: list[dict]) -> str:
    path = Path("/scope") / f"{run_id}.json"
    document = {
        "schema_version": 1,
        "program_url": parsed["program_url"],
        "platform": parsed["platform"],
        "handle": parsed["handle"],
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "rules": rules,
    }
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(document, indent=2, ensure_ascii=False))
    temporary.chmod(0o444)
    temporary.replace(path)
    return str(path)


async def invoke_agent(role: str, task: str, run_id: str, input_data: dict) -> dict:
    job_id = db.create_agent_job(run_id, role, task)
    payload = {"task": task, "run_id": run_id, "input": input_data}
    try:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(3700, connect=10)) as client:
                for attempt in range(6):
                    try:
                        response = await client.post(
                            f"http://{role}-agent:8000/run",
                            json=payload,
                            headers={"Authorization": f"Bearer {DISPATCH_TOKEN}"},
                        )
                        break
                    except httpx.ConnectError:
                        if attempt == 5:
                            raise
                        await asyncio.sleep(5)
            result = response.json()
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"{role} agent is unavailable") from exc
        if response.status_code != 200 or not result.get("ok"):
            raise RuntimeError(f"{role} agent failed: {str(result.get('error', 'unknown error'))[-1000:]}")
        if not isinstance(result.get("result"), dict):
            raise RuntimeError(f"{role} agent returned an invalid result")
        db.finish_agent_job(job_id, "completed")
        return result["result"]
    except Exception as exc:
        db.finish_agent_job(job_id, "failed", type(exc).__name__)
        raise


def load_evidence(run_id: str, evidence_ids: list[str]) -> list[dict]:
    documents = []
    root = Path("/evidence").resolve()
    for evidence in db.get_evidence(run_id, evidence_ids)[:30]:
        item = {"id": evidence["id"], "kind": evidence["kind"], "metadata": evidence["metadata"]}
        path = Path(evidence["path"]).resolve()
        if not path.is_relative_to(root) or path.suffix != ".json":
            documents.append(item)
            continue
        raw = path.read_text(errors="replace")[:2_000_000]
        try:
            item["document"] = json.loads(raw)
        except json.JSONDecodeError:
            item["document"] = raw
        documents.append(item)
    return documents


def validate_result(run: dict, result: dict) -> tuple[list[dict], list[dict]]:
    if len(json.dumps(result)) > 4_000_000:
        raise ValueError("agent result is too large")
    assets, findings = result.get("assets", []), result.get("findings", [])
    if not isinstance(assets, list) or not isinstance(findings, list) or len(assets) > 1000 or len(findings) > 50:
        raise ValueError("invalid agent result collections")
    scope = Scope.load(run["scope_path"])
    clean_assets = []
    for asset in assets:
        if isinstance(asset, str):
            asset = {"type": "url", "value": asset}
        if not isinstance(asset, dict):
            raise ValueError("invalid asset entry")
        value = str(asset.get("value", ""))
        scope.check_asset(value)
        clean_assets.append({
            "type": str(asset.get("type", "url"))[:30], "value": value,
            "metadata": asset.get("metadata", {}) if isinstance(asset.get("metadata", {}), dict) else {},
        })
    clean_findings = []
    for finding in findings:
        title, description = str(finding.get("title", "")).strip(), str(finding.get("description", "")).strip()
        asset = str(finding.get("asset", ""))
        if not title or not description or len(title) > 500 or len(description) > 50000:
            raise ValueError("finding title/description is missing or too long")
        scope.check_asset(asset)
        evidence = finding.get("evidence", [])
        steps = finding.get("steps", [])
        if not isinstance(evidence, list) or not all(isinstance(v, str) for v in evidence):
            raise ValueError("invalid finding evidence")
        if not isinstance(steps, list) or len(steps) > 100:
            raise ValueError("invalid finding steps")
        known = {row["id"] for row in db.get_evidence(run["id"], evidence)}
        if set(evidence) != known:
            raise ValueError("finding references unknown evidence")
        clean_findings.append({
            "title": title, "asset": asset, "description": description,
            "steps": [str(step)[:10000] for step in steps], "evidence": list(dict.fromkeys(evidence)),
        })
    return clean_assets, clean_findings


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/dashboard", include_in_schema=False)
def dashboard():
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
        },
    )


@app.get("/control/dashboard", dependencies=[Depends(admin)])
def dashboard_overview():
    return db.dashboard_overview()


@app.get("/control/dashboard/findings", dependencies=[Depends(admin)])
def dashboard_findings(
    status: str | None = Query(default=None),
    q: str = Query(default="", max_length=120),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    if status is not None and status not in FINDING_STATUSES:
        raise HTTPException(400, "invalid finding status")
    return db.dashboard_findings(status, q.strip() or None, limit, offset)


@app.get("/control/dashboard/assets", dependencies=[Depends(admin)])
def dashboard_assets(
    q: str = Query(default="", max_length=120),
    asset_type: str | None = Query(default=None, max_length=30),
    run_id: str | None = Query(default=None, max_length=36),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    if run_id is not None and not re.fullmatch(r"[0-9a-f-]{36}", run_id):
        raise HTTPException(400, "invalid run ID")
    return db.dashboard_assets(
        q.strip() or None,
        asset_type.strip() if asset_type and asset_type.strip() else None,
        run_id,
        limit,
        offset,
    )


def dashboard_coverage(workstreams: dict, jobs: list[dict]) -> dict:
    items = []
    for role in ("recon", "webapp", "browser"):
        workstream = workstreams.get(role, {}) if isinstance(workstreams, dict) else {}
        raw_targets = workstream.get("assets", []) if isinstance(workstream, dict) else []
        if not isinstance(raw_targets, list):
            raw_targets = []
        targets = [target for target in raw_targets if isinstance(target, str) and target.strip()]
        role_jobs = [job for job in jobs if job.get("role") == role and job.get("task") == "execute"]
        statuses = {job.get("status") for job in role_jobs}
        if "completed" in statuses:
            status = "completed"
        elif "running" in statuses:
            status = "running"
        elif "failed" in statuses:
            status = "failed"
        else:
            status = "pending" if targets else "not_planned"
        items.append({
            "role": role,
            "status": status,
            "targets_count": len(targets),
            "targets": targets[:100],
            "targets_truncated": len(targets) > 100,
        })

    planned = [item for item in items if item["targets_count"]]
    completed = sum(item["status"] == "completed" for item in planned)
    return {
        "planned_workstreams": len(planned),
        "completed_workstreams": completed,
        "progress_percent": round(completed * 100 / len(planned)) if planned else 0,
        "items": items,
        "note": (
            "Progress measures completed planned workstreams only; it does not mean "
            "every authorized URL or feature was tested."
        ),
    }


@app.get("/control/dashboard/runs/{run_id}", dependencies=[Depends(admin)])
def dashboard_run(run_id: str):
    if not re.fullmatch(r"[0-9a-f-]{36}", run_id):
        raise HTTPException(404, "run not found")
    result = db.dashboard_run(run_id)
    if not result:
        raise HTTPException(404, "run not found")
    result["coverage"] = dashboard_coverage(
        result["run"].get("workstreams", {}),
        result.get("jobs", []),
    )
    return result


@app.post("/control/templates", dependencies=[Depends(admin)])
def create_engagement_template(body: dict = Body(...)):
    name = body.get("name")
    category = body.get("category")
    description = body.get("description", "")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
        raise HTTPException(400, "template name must contain 1 to 80 characters")
    if not isinstance(category, str) or category not in RUN_CATEGORIES:
        raise HTTPException(400, "invalid engagement category")
    if not isinstance(description, str) or len(description) > 500:
        raise HTTPException(400, "template description must be at most 500 characters")
    template = db.create_engagement_template(name.strip(), category, description.strip())
    if not template:
        raise HTTPException(409, "a template with that name already exists")
    return template


@app.delete("/control/templates/{template_id}", dependencies=[Depends(admin)])
def delete_engagement_template(template_id: str):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,39}", template_id):
        raise HTTPException(404, "template not found")
    if not db.delete_engagement_template(template_id):
        raise HTTPException(409, "built-in or in-use templates cannot be deleted")
    return {"template_id": template_id, "deleted": True}


@app.post("/control/runs/{run_id}/relations", dependencies=[Depends(admin)])
def add_run_relation(run_id: str, body: dict = Body(...)):
    run_or_404(run_id)
    related_run_id = str(body.get("related_run_id", ""))
    if not re.fullmatch(r"[0-9a-f-]{36}", related_run_id):
        raise HTTPException(400, "invalid related run ID")
    if related_run_id == run_id:
        raise HTTPException(400, "a run cannot be related to itself")
    run_or_404(related_run_id)
    relation_type = body.get("relation_type")
    if relation_type not in ("related_to", "follow_up_of"):
        raise HTTPException(400, "invalid relation type")
    try:
        created = db.add_run_relation(run_id, related_run_id, relation_type)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "run_id": run_id,
        "related_run_id": related_run_id,
        "relation_type": relation_type,
        "created": created,
    }


@app.delete("/control/runs/{run_id}/relations/{related_run_id}", dependencies=[Depends(admin)])
def remove_run_relation(run_id: str, related_run_id: str, relation_type: str):
    run_or_404(run_id)
    run_or_404(related_run_id)
    if relation_type not in ("related_to", "follow_up_of"):
        raise HTTPException(400, "invalid relation type")
    removed = db.remove_run_relation(run_id, related_run_id, relation_type)
    if not removed:
        raise HTTPException(404, "run relation not found")
    return {"run_id": run_id, "related_run_id": related_run_id, "removed": True}


@app.post("/control/runs/{run_id}/pause", dependencies=[Depends(admin)])
async def pause_run(run_id: str):
    run_or_404(run_id)
    result = db.request_run_control(run_id, "pause")
    if not result:
        raise HTTPException(409, "run cannot be paused in its current state")
    return {"run_id": run_id, **result}


@app.post("/control/runs/{run_id}/resume", dependencies=[Depends(admin)])
def resume_run(run_id: str):
    run_or_404(run_id)
    if not db.resume_run(run_id):
        raise HTTPException(409, "only a paused run can be resumed")
    return {
        "run_id": run_id,
        "status": "ready",
        "next_action": "send /dispatch <run_id> in the originating Telegram chat",
    }


@app.post("/control/runs/{run_id}/cancel", dependencies=[Depends(admin)])
async def cancel_run(run_id: str):
    run_or_404(run_id)
    result = db.request_run_control(run_id, "cancel")
    if not result:
        raise HTTPException(409, "run cannot be cancelled in its current state")
    if result["status"] == "cancelled":
        tools.revoke_credential_grant(run_id)
    return {"run_id": run_id, **result}


@app.post("/control/runs/{run_id}/archive", dependencies=[Depends(admin)])
def archive_run(run_id: str):
    run_or_404(run_id)
    if not db.archive_run(run_id):
        raise HTTPException(409, "only terminal runs without active agent jobs can be archived")
    return {"run_id": run_id, "archived": True}


@app.post("/control/runs/{run_id}/restore", dependencies=[Depends(admin)])
def restore_run(run_id: str):
    run_or_404(run_id)
    if not db.restore_run(run_id):
        raise HTTPException(409, "run is not archived")
    return {"run_id": run_id, "archived": False}


@app.post("/control/runs", dependencies=[Depends(admin)])
async def create_run(request: Request, body: dict = Body(...)):
    program_url = str(body.get("program_url", ""))
    chat_id = str(body.get("chat_id", ""))
    template_id = body.get("template_id")
    if not chat_id or len(chat_id) > 100:
        raise HTTPException(400, "invalid chat ID")
    if template_id is not None and (
        not isinstance(template_id, str)
        or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,39}", template_id)
    ):
        raise HTTPException(400, "invalid template ID")
    if template_id and not db.get_engagement_template(template_id):
        raise HTTPException(400, "unknown engagement template")
    parsed, rules = await fetch_scope(program_url, request.headers.get("X-Platform-Authorization"))
    run_id = str(uuid.uuid4())
    scope_path = write_scope(run_id, parsed, rules)
    run = db.create_run({
        "id": run_id, **parsed, "scope_path": scope_path, "chat_id": chat_id,
        "template_id": template_id,
    })
    return {"run_id": run_id, "platform": run["platform"], "chat_id": chat_id, "scope_count": sum(r["in_scope"] for r in rules), "scope_path": scope_path}


@app.post("/control/runs/{run_id}/credentials", dependencies=[Depends(admin)])
def grant_credentials(run_id: str, request: Request, body: dict = Body(...)):
    run = run_or_404(run_id)
    if not body.get("automation_confirmed") or not hmac.compare_digest(run["chat_id"], str(body.get("chat_id", ""))):
        raise HTTPException(403, "automation policy and chat ownership must be confirmed")
    if run["status"] not in ("intake", "ready", "planned", "validating"):
        raise HTTPException(409, "credentials cannot be renewed in this run state")
    encoded = request.headers.get("X-Test-Accounts", "")
    try:
        accounts = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    except (ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(400, "invalid test-account vault value") from exc
    if not isinstance(accounts, list) or len(accounts) != 2:
        raise HTTPException(400, "exactly two test accounts are required")
    for account in accounts:
        if not isinstance(account, dict) or any(not isinstance(account.get(k), str) or not account[k] or len(account[k]) > 1024 for k in ("username", "password")):
            raise HTTPException(400, "each account needs a username and password")
    tools.store_credential_grant(run_id, accounts)
    resume_validation = run["status"] == "validating"
    db.update_run(run_id, **({"automation_confirmed": True} if resume_validation else {"status": "ready", "automation_confirmed": True}))
    return {"run_id": run_id, "accounts_granted": 2, "automation_confirmed": True, "next_action": "collect" if resume_validation else "plan"}


@app.post("/agent/runs/{run_id}/result")
def store_agent_result(run_id: str, body: dict = Body(...), role: str = Depends(agent_role)):
    if role not in ("recon", "webapp", "browser", "lateral"):
        raise HTTPException(403, "role cannot submit specialist results")
    run = run_or_404(run_id)
    if run["status"] not in ("testing", "pause_requested", "cancel_requested"):
        raise HTTPException(409, "run is not in an allowed specialist state")
    assets, findings = validate_result(run, body)
    asset_count = db.add_assets(run_id, role, assets)
    finding_ids = db.add_findings(run_id, role, findings)
    return {"assets_added": asset_count, "finding_ids": finding_ids}


@app.post("/control/runs/{run_id}/plan", dependencies=[Depends(admin)])
async def plan(run_id: str):
    run = run_or_404(run_id)
    if run["status"] != "ready" or not run.get("automation_confirmed") or not tools.has_credential_grant(run_id):
        raise HTTPException(409, "run needs policy confirmation and two unexpired account grants")
    if run["workstreams"]:
        db.update_run(run_id, status="planned")
        return {"run_id": run_id, "workstreams": run["workstreams"]}
    document = scope_json(run)
    result = await invoke_agent("planner", "plan", run_id, {"scope": document})
    workstreams = result.get("workstreams")
    if not isinstance(workstreams, dict) or set(workstreams) != {"recon", "webapp", "browser"}:
        raise ValueError("planner must return recon, webapp, and browser workstreams")
    scope = Scope.load(run["scope_path"])
    for value in workstreams.values():
        if not isinstance(value, dict) or not isinstance(value.get("objective"), str) or not isinstance(value.get("assets"), list):
            raise ValueError("invalid workstream")
        for asset in value["assets"]:
            scope.check_workstream_asset(str(asset))
    db.update_run(run_id, status="planned", workstreams=Jsonb(workstreams))
    return {"run_id": run_id, "workstreams": workstreams}


@app.post("/control/runs/{run_id}/dispatch", dependencies=[Depends(admin)])
async def dispatch(run_id: str):
    run = run_or_404(run_id)
    if run["status"] != "planned" or not tools.has_credential_grant(run_id):
        raise HTTPException(409, "run is not planned or account grants expired")
    if not db.start_dispatch(run_id):
        raise HTTPException(409, "run is no longer planned")

    async def execute(role: str):
        workstream = run["workstreams"].get(role, {})
        if not workstream.get("assets"):
            return role, {"skipped": True}
        result = await invoke_agent(role, "execute", run_id, {
            "scope": scope_json(run), "workstream": workstream,
        })
        return role, result

    async def stop_if_requested():
        status = db.apply_requested_run_control(run_id)
        if status in ("paused", "cancelled"):
            if status == "cancelled":
                tools.revoke_credential_grant(run_id)
            return {
                "run_id": run_id,
                "status": status,
                "findings": len(db.list_findings(run_id)),
                "assets": db.count_assets(run_id),
            }
        return None

    # Concurrent Hermes sessions exhaust the upstream provider and can lose final results.
    completed = db.completed_workstreams(run_id)
    failures = {}
    for role in ("recon", "webapp", "browser"):
        stopped = await stop_if_requested()
        if stopped:
            return stopped
        if role in completed:
            continue
        try:
            await execute(role)
        except Exception as exc:
            failures[role] = str(exc)[-500:]
        stopped = await stop_if_requested()
        if stopped:
            return stopped

    if failures:
        db.record_event(run_id, "specialist_failed", failures)
        if len(failures) == 3:
            if db.finish_dispatch(run_id, "test_failed"):
                raise HTTPException(502, {"message": "all specialists failed", "failures": failures})
            stopped = await stop_if_requested()
            if stopped:
                return stopped
            raise HTTPException(409, "run state changed before dispatch could finish")

    stopped = await stop_if_requested()
    if stopped:
        return stopped
    findings = db.list_findings(run_id)
    lateral_error = None
    if findings and "lateral" not in completed:
        lateral_input = {
            "scope": scope_json(run), "findings": findings,
            "evidence": load_evidence(run_id, list({eid for finding in findings for eid in finding["evidence"]})),
        }
        try:
            await invoke_agent("lateral", "execute", run_id, lateral_input)
        except Exception as exc:
            # Existing candidates must still reach independent validation.
            lateral_error = str(exc)[-500:]
        stopped = await stop_if_requested()
        if stopped:
            return stopped
    elif not db.finish_dispatch(run_id, "no_findings"):
        stopped = await stop_if_requested()
        if stopped:
            return stopped
        raise HTTPException(409, "run state changed before dispatch could finish")
    return {"run_id": run_id, "status": db.get_run(run_id)["status"], "findings": len(db.list_findings(run_id)), "assets": db.count_assets(run_id), "lateral_error": lateral_error, "specialist_errors": failures or None}


@app.get("/control/runs/{run_id}/findings", dependencies=[Depends(admin)])
def findings(run_id: str, status: str | None = None):
    run = run_or_404(run_id)
    if status == "pending" and run["status"] == "testing":
        current = db.begin_validation(run_id)
        if current != "validating":
            db.apply_requested_run_control(run_id)
            raise HTTPException(409, "run is paused or cancelled")
    elif run["status"] in ("pause_requested", "paused", "cancel_requested", "cancelled"):
        db.apply_requested_run_control(run_id)
        raise HTTPException(409, "run is paused or cancelled")
    return {"run_id": run_id, "chat_id": run["chat_id"], "findings": db.list_findings(run_id, status)}


@app.get("/control/agents", dependencies=[Depends(admin)])
def list_agents(chat_id: str):
    return {"chat_id": chat_id, "agents": db.list_agent_jobs(chat_id)}


@app.get("/control/agents/{job_id}", dependencies=[Depends(admin)])
def agent_status(job_id: str, chat_id: str):
    if not re.fullmatch(r"[0-9a-f-]{36}", job_id):
        raise HTTPException(404, "agent job not found")
    job = db.get_agent_job(job_id, chat_id)
    if not job:
        raise HTTPException(404, "agent job not found")
    return {"chat_id": chat_id, "agent": job}


@app.get("/control/agents/{job_id}/report", dependencies=[Depends(admin)])
def agent_report(job_id: str, chat_id: str):
    if not re.fullmatch(r"[0-9a-f-]{36}", job_id):
        raise HTTPException(404, "agent job not found")
    job = db.get_agent_job(job_id, chat_id)
    if not job:
        raise HTTPException(404, "agent job not found")
    run = run_or_404(job["run_id"])
    if job["status"] != "completed":
        raise HTTPException(409, "agent job has not completed")
    if run["status"] not in ("awaiting_approval", "approved", "rejected", "submitting", "submitted"):
        raise HTTPException(409, "the run has not completed validation and report generation")
    reports = [finding["report"] for finding in db.list_findings(run["id"], "validated") if finding.get("report")]
    if not reports:
        raise HTTPException(409, "no validated report is available for this run")
    return {
        "chat_id": chat_id, "run_id": run["id"], "agent": job,
        "platform": run["platform"], "reports": reports,
    }


@app.post("/control/runs/{run_id}/findings/{finding_id}/validate", dependencies=[Depends(admin)])
async def validate(run_id: str, finding_id: str):
    run = run_or_404(run_id)
    if run["status"] != "validating":
        raise HTTPException(409, "run is not in validation state")
    finding = db.get_finding(run_id, finding_id)
    if not finding or finding["status"] != "pending":
        raise HTTPException(404, "pending finding not found")
    candidate = {key: finding[key] for key in ("id", "title", "asset", "description", "steps", "evidence")}
    result = await invoke_agent("validator", "validate", run_id, {
        "scope": scope_json(run), "finding": candidate, "evidence": load_evidence(run_id, finding["evidence"]),
    })
    confidence, reproduced = result.get("confidence"), result.get("reproduced")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not isinstance(reproduced, bool):
        raise ValueError(f"validator returned invalid confidence/reproduced values: confidence={confidence!r}, reproduced={reproduced!r}")
    status = validation_status(float(confidence), reproduced, THRESHOLD)
    evidence = result.get("evidence", [])
    if not isinstance(evidence, list) or not all(isinstance(v, str) for v in evidence):
        raise ValueError("invalid validator evidence")
    known = {row["id"] for row in db.get_evidence(run_id, evidence)}
    if set(evidence) != known:
        raise ValueError("validator references unknown evidence")
    db.add_validation_evidence(finding_id, evidence)
    db.set_validation(run_id, finding_id, status, float(confidence), str(result.get("notes", ""))[:50000])
    return {"finding_id": finding_id, "status": status, "confidence": confidence, "notes": result.get("notes", "")}


@app.post("/control/runs/{run_id}/report", dependencies=[Depends(admin)])
async def report(run_id: str):
    run = run_or_404(run_id)
    if run["status"] == "awaiting_approval":
        return {
            "run_id": run_id, "chat_id": run["chat_id"], "platform": run["platform"],
            "approval_challenge": run["approval_challenge"],
            "reports": [finding["report"] for finding in db.list_findings(run_id, "validated")],
        }
    if run["status"] not in ("validating", "validation_complete"):
        raise HTTPException(409, "run is not ready for reporting")
    if db.list_findings(run_id, "pending"):
        raise HTTPException(409, "pending findings remain")
    validated = db.list_findings(run_id, "validated")
    if not validated or any(float(f["confidence"]) < THRESHOLD for f in validated):
        raise HTTPException(409, "no independently validated findings are reportable")
    reporter_input = [{
        "id": f["id"], "title": f["title"], "asset": f["asset"], "description": f["description"],
        "steps": f["steps"], "evidence": f["evidence"], "confidence": f["confidence"],
    } for f in validated]
    result = await invoke_agent("reporter", "report", run_id, {"platform": run["platform"], "findings": reporter_input})
    reports = result.get("reports")
    expected_ids = {f["id"] for f in validated}
    returned_ids = {r.get("finding_id") for r in reports if isinstance(r, dict)} if isinstance(reports, list) else set()
    if not isinstance(reports, list) or returned_ids != expected_ids or len(reports) != len(expected_ids):
        raise ValueError(f"reporter must return exactly one report for every validated finding: expected {sorted(expected_ids)}, got {sorted(returned_ids)}")
    by_id = {f["id"]: f for f in validated}
    for report_value in reports:
        original = by_id[report_value["finding_id"]]
        submission = report_value.get("submission", {})
        if report_value.get("asset") != original["asset"] or not isinstance(submission, dict) or not submission.get("title") or not submission.get("description"):
            raise ValueError("report asset or submission is invalid")
        if report_value.get("severity") not in ("critical", "high", "medium", "low"):
            raise ValueError("report severity is invalid")
    # Fits Telegram's 64-byte callback_data limit with the run UUID and action prefix.
    challenge = secrets.token_hex(8)
    db.save_reports(run_id, reports, challenge)
    return {"run_id": run_id, "chat_id": run["chat_id"], "platform": run["platform"], "approval_challenge": challenge, "reports": reports}


@app.post("/control/runs/{run_id}/decision", dependencies=[Depends(admin)])
def decision(run_id: str, body: dict = Body(...)):
    run = run_or_404(run_id)
    findings = db.list_findings(run_id, "validated")
    if not approval_allowed(run, findings, str(body.get("challenge", "")), str(body.get("chat_id", ""))):
        raise HTTPException(403, "approval gate rejected the decision")
    choice = body.get("decision")
    if choice not in ("approve", "reject"):
        raise HTTPException(400, "decision must be approve or reject")
    approved = choice == "approve"
    db.record_decision(run_id, approved, str(body.get("feedback", ""))[:20000])
    tools.revoke_credential_grant(run_id)
    return {"run_id": run_id, "decision": choice, "platform": run["platform"], "chat_id": run["chat_id"]}


@app.post("/control/runs/{run_id}/submit", dependencies=[Depends(admin)])
async def submit(run_id: str, request: Request):
    run = run_or_404(run_id)
    if run["status"] != "approved" or not db.begin_submission(run_id):
        raise HTTPException(403, "submission requires an approved run")
    reports = [f for f in db.list_findings(run_id, "validated") if f.get("report")]
    if not reports:
        db.update_run(run_id, status="approved")
        raise HTTPException(409, "no reports to submit")
    submitted = []
    try:
        for finding in reports:
            if finding.get("external_id"):
                submitted.append({"finding_id": finding["id"], "external_id": finding["external_id"]})
                continue
            external_id = await submit_report(run, finding["report"], request.headers.get("X-Platform-Authorization"))
            db.mark_submitted(run_id, finding["id"], external_id, False)
            submitted.append({"finding_id": finding["id"], "external_id": external_id})
    except Exception:
        db.update_run(run_id, status="approved")
        raise
    db.update_run(run_id, status="submitted")
    if run["platform"] == "hackerone":
        for item in submitted:
            item["note"] = "HackerOne API created a report intent; finish any platform-required fields in the UI."
    return {"run_id": run_id, "status": "submitted", "submitted": submitted}


@app.exception_handler(ScopeError)
async def scope_error(_, exc: ScopeError):
    from fastapi.responses import JSONResponse
    return JSONResponse({"error": str(exc)}, status_code=403)


@app.exception_handler(PlatformError)
async def platform_error(_, exc: PlatformError):
    from fastapi.responses import JSONResponse
    return JSONResponse({"error": str(exc)}, status_code=502)


@app.exception_handler(ValueError)
async def value_error(_, exc: ValueError):
    from fastapi.responses import JSONResponse
    return JSONResponse({"error": str(exc)}, status_code=400)
