from __future__ import annotations

import json
import os
import uuid
from contextlib import contextmanager
from datetime import datetime

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

DSN = os.environ["DATABASE_URL"]


@contextmanager
def connection():
    with psycopg.connect(DSN, row_factory=dict_row) as conn:
        yield conn


def _clean(value):
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def audit(conn, run_id: str | None, event: str, data: dict | None = None):
    conn.execute(
        "INSERT INTO audit_log(run_id,event,data) VALUES (%s,%s,%s)",
        (run_id, event, Jsonb(data or {})),
    )


def record_event(run_id: str, event: str, data: dict | None = None):
    with connection() as conn:
        audit(conn, run_id, event, data or {})


def create_run(run: dict):
    template_id = run.get("template_id") or ("owned-lab" if run["platform"] == "lab" else "standard-web")
    with connection() as conn:
        template = conn.execute(
            "SELECT category FROM engagement_templates WHERE id=%s", (template_id,)
        ).fetchone()
        if not template:
            raise ValueError("unknown engagement template")
        values = run | {"category": template["category"], "template_id": template_id}
        conn.execute(
            """INSERT INTO runs(
                   id,program_url,platform,handle,scope_path,chat_id,status,category,template_id
               ) VALUES (
                   %(id)s,%(program_url)s,%(platform)s,%(handle)s,%(scope_path)s,%(chat_id)s,
                   'intake',%(category)s,%(template_id)s
               )""",
            values,
        )
        audit(conn, run["id"], "run_created", {
            "platform": run["platform"], "handle": run["handle"],
            "category": template["category"], "template_id": template_id,
        })
    return get_run(run["id"])


def get_run(run_id: str) -> dict | None:
    with connection() as conn:
        return conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()


def get_engagement_template(template_id: str) -> dict | None:
    with connection() as conn:
        row = conn.execute(
            """SELECT id,name,category,description,built_in,created_at
               FROM engagement_templates WHERE id=%s""",
            (template_id,),
        ).fetchone()
    return _clean(row) if row else None


def create_engagement_template(name: str, category: str, description: str) -> dict | None:
    template_id = uuid.uuid4().hex[:16]
    with connection() as conn:
        row = conn.execute(
            """INSERT INTO engagement_templates(id,name,category,description,built_in)
               VALUES (%s,%s,%s,%s,false)
               ON CONFLICT(name) DO NOTHING
               RETURNING id,name,category,description,built_in,created_at""",
            (template_id, name, category, description),
        ).fetchone()
        if row:
            audit(conn, None, "engagement_template_created", {"template_id": template_id, "category": category})
        return _clean(row) if row else None


def delete_engagement_template(template_id: str) -> bool:
    with connection() as conn:
        row = conn.execute(
            """DELETE FROM engagement_templates t
               WHERE t.id=%s AND t.built_in=false
                 AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.template_id=t.id)
               RETURNING id""",
            (template_id,),
        ).fetchone()
        if row:
            audit(conn, None, "engagement_template_deleted", {"template_id": template_id})
        return row is not None


def add_run_relation(run_id: str, related_run_id: str, relation_type: str) -> bool:
    if run_id == related_run_id:
        raise ValueError("a run cannot be related to itself")
    if relation_type not in ("related_to", "follow_up_of"):
        raise ValueError("invalid run relation")
    if relation_type == "related_to":
        run_id, related_run_id = sorted((run_id, related_run_id))
    with connection() as conn:
        rows = conn.execute(
            "SELECT id FROM runs WHERE id=ANY(%s) ORDER BY id FOR UPDATE",
            ([run_id, related_run_id],),
        ).fetchall()
        if len(rows) != 2:
            return False
        if relation_type == "follow_up_of":
            cycle = conn.execute(
                """WITH RECURSIVE ancestors(id) AS (
                       SELECT %s::text
                       UNION
                       SELECT rel.related_run_id
                       FROM run_relations rel JOIN ancestors a ON rel.run_id=a.id
                       WHERE rel.relation_type='follow_up_of'
                   )
                   SELECT EXISTS(SELECT 1 FROM ancestors WHERE id=%s) AS cycle""",
                (related_run_id, run_id),
            ).fetchone()["cycle"]
            if cycle:
                raise ValueError("follow-up relation would create a cycle")
        row = conn.execute(
            """INSERT INTO run_relations(run_id,related_run_id,relation_type)
               VALUES (%s,%s,%s) ON CONFLICT DO NOTHING
               RETURNING run_id""",
            (run_id, related_run_id, relation_type),
        ).fetchone()
        if row:
            audit(conn, run_id, "run_relation_added", {
                "related_run_id": related_run_id, "relation_type": relation_type,
            })
        return row is not None


def remove_run_relation(run_id: str, related_run_id: str, relation_type: str) -> bool:
    if relation_type == "related_to":
        run_id, related_run_id = sorted((run_id, related_run_id))
    with connection() as conn:
        row = conn.execute(
            """DELETE FROM run_relations
               WHERE run_id=%s AND related_run_id=%s AND relation_type=%s
               RETURNING run_id""",
            (run_id, related_run_id, relation_type),
        ).fetchone()
        if row:
            audit(conn, run_id, "run_relation_removed", {
                "related_run_id": related_run_id, "relation_type": relation_type,
            })
        return row is not None


def dashboard_overview(limit: int = 100) -> dict:
    with connection() as conn:
        runs = conn.execute(
            """SELECT r.id,r.platform,r.handle,r.status,r.category,r.template_id,
                      r.created_at,r.updated_at,r.archived_at,
                      (SELECT count(*) FROM findings f WHERE f.run_id=r.id) AS finding_count,
                      (SELECT count(*) FROM findings f WHERE f.run_id=r.id AND f.status='validated') AS validated_count,
                      (SELECT count(*) FROM agent_jobs j WHERE j.run_id=r.id) AS agent_job_count,
                      (SELECT count(*) FROM agent_jobs j WHERE j.run_id=r.id AND j.status='running') AS running_job_count
               FROM runs r ORDER BY r.created_at DESC LIMIT %s""",
            (limit,),
        ).fetchall()
        statuses = conn.execute(
            "SELECT status,count(*) AS count FROM runs GROUP BY status ORDER BY status"
        ).fetchall()
        totals = conn.execute(
            """SELECT
                   (SELECT count(*) FROM runs) AS total_runs,
                   (SELECT count(*) FROM runs WHERE status IN
                    ('intake','ready','planned','testing','validating','validation_complete',
                    'awaiting_approval','approved','submitting','pause_requested','cancel_requested')) AS active_runs,
                   (SELECT count(*) FROM runs WHERE status='paused' AND archived_at IS NULL) AS paused_runs,
                   (SELECT count(*) FROM runs WHERE archived_at IS NOT NULL) AS archived_runs,
                   (SELECT count(*) FROM agent_jobs WHERE status='running') AS running_agent_jobs,
                   (SELECT count(*) FROM findings WHERE status='validated') AS validated_findings"""
        ).fetchone()
        jobs = conn.execute(
            """SELECT j.id,j.run_id,j.role,j.task,j.process,j.status,j.error,j.started_at,j.completed_at
               FROM agent_jobs j JOIN runs r ON r.id=j.run_id
               ORDER BY j.started_at DESC LIMIT 100"""
        ).fetchall()
        templates = conn.execute(
            """SELECT id,name,category,description,built_in,created_at
               FROM engagement_templates ORDER BY built_in DESC,name"""
        ).fetchall()
    return {
        "runs": [_clean(row) for row in runs],
        "run_statuses": [_clean(row) for row in statuses],
        "totals": _clean(totals),
        "recent_agent_jobs": [_clean(row) for row in jobs],
        "templates": [_clean(row) for row in templates],
    }


def dashboard_findings(
    status: str | None = None,
    search: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> dict:
    conditions = []
    params = []
    if status:
        conditions.append("f.status=%s")
        params.append(status)
    if search:
        conditions.append(
            "(f.title ILIKE %s OR f.asset ILIKE %s OR r.handle ILIKE %s OR f.run_id ILIKE %s)"
        )
        params.extend([f"%{search}%"] * 4)
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    joins = " FROM findings f JOIN runs r ON r.id=f.run_id"
    with connection() as conn:
        total = conn.execute(
            f"SELECT count(*) AS count{joins}{where}", params
        ).fetchone()["count"]
        rows = conn.execute(
            f"""SELECT f.id,f.run_id,r.handle AS run_handle,r.platform,
                       r.status AS run_status,r.category,r.archived_at,
                       f.title,f.asset,f.source_role,f.status,f.confidence,
                       f.created_at,f.updated_at
                {joins}{where}
                ORDER BY f.created_at DESC,f.id DESC LIMIT %s OFFSET %s""",
            [*params, limit, offset],
        ).fetchall()
    return {
        "findings": [_clean(row) for row in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def dashboard_assets(
    search: str | None = None,
    asset_type: str | None = None,
    run_id: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> dict:
    conditions = []
    params = []
    if asset_type:
        conditions.append("a.type=%s")
        params.append(asset_type)
    if run_id:
        conditions.append("a.run_id=%s")
        params.append(run_id)
    if search:
        conditions.append(
            "(a.value ILIKE %s OR a.type ILIKE %s OR r.handle ILIKE %s OR a.run_id ILIKE %s)"
        )
        params.extend([f"%{search}%"] * 4)
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    joins = " FROM assets a JOIN runs r ON r.id=a.run_id"
    with connection() as conn:
        summary = conn.execute(
            f"""SELECT count(*) AS total,count(DISTINCT a.value) AS unique_count
                {joins}{where}""",
            params,
        ).fetchone()
        rows = conn.execute(
            f"""SELECT a.id,a.run_id,r.handle AS run_handle,r.platform,
                       r.status AS run_status,r.archived_at,a.type,a.value,a.created_at
                {joins}{where}
                ORDER BY a.created_at DESC,a.id DESC LIMIT %s OFFSET %s""",
            [*params, limit, offset],
        ).fetchall()
    return {
        "assets": [_clean(row) for row in rows],
        "total": summary["total"],
        "unique_count": summary["unique_count"],
        "limit": limit,
        "offset": offset,
    }


def dashboard_run(run_id: str) -> dict | None:
    with connection() as conn:
        run = conn.execute(
            """SELECT id,program_url,platform,handle,status,category,template_id,
                      automation_confirmed,workstreams,created_at,updated_at,archived_at
               FROM runs WHERE id=%s""",
            (run_id,),
        ).fetchone()
        if not run:
            return None
        jobs = conn.execute(
            """SELECT id,role,task,process,status,error,started_at,completed_at
               FROM agent_jobs WHERE run_id=%s ORDER BY started_at""",
            (run_id,),
        ).fetchall()
        findings = conn.execute(
            """SELECT id,source_role,title,asset,description,steps,evidence,status,confidence,
                      validator_notes,report,external_id,created_at,updated_at
               FROM findings WHERE run_id=%s ORDER BY created_at,id""",
            (run_id,),
        ).fetchall()
        audit_events = conn.execute(
            """SELECT event,data,created_at FROM audit_log
               WHERE run_id=%s ORDER BY created_at DESC,id DESC LIMIT 100""",
            (run_id,),
        ).fetchall()
        related_runs = conn.execute(
            """SELECT rr.relation_type,rr.run_id AS source_run_id,
                      rr.related_run_id AS target_run_id,rr.created_at,
                      other.id AS other_run_id,other.handle AS other_handle,
                      other.platform AS other_platform,other.status AS other_status
               FROM run_relations rr
               JOIN runs other ON other.id=CASE
                   WHEN rr.run_id=%s THEN rr.related_run_id ELSE rr.run_id END
               WHERE rr.run_id=%s OR rr.related_run_id=%s
               ORDER BY rr.created_at,rr.relation_type""",
            (run_id, run_id, run_id),
        ).fetchall()
        assets = conn.execute(
            """SELECT id,type,value,created_at FROM assets
               WHERE run_id=%s ORDER BY created_at DESC,id DESC LIMIT 200""",
            (run_id,),
        ).fetchall()
        assets_count = conn.execute(
            "SELECT count(*) AS count FROM assets WHERE run_id=%s", (run_id,)
        ).fetchone()["count"]
        evidence = conn.execute(
            """SELECT id,kind,metadata,created_at FROM evidence
               WHERE run_id=%s ORDER BY created_at DESC LIMIT 100""",
            (run_id,),
        ).fetchall()
    return {
        "run": _clean(run),
        "jobs": [_clean(row) for row in jobs],
        "findings": [_clean(row) for row in findings],
        "audit_events": [_clean(row) for row in audit_events],
        "related_runs": [_clean(row) for row in related_runs],
        "assets": [_clean(row) for row in assets],
        "assets_count": assets_count,
        "evidence": [_clean(row) for row in evidence],
    }


def create_agent_job(run_id: str, role: str, task: str) -> str:
    job_id = str(uuid.uuid4())
    with connection() as conn:
        if task == "execute":
            run = conn.execute(
                "SELECT status FROM runs WHERE id=%s FOR UPDATE", (run_id,)
            ).fetchone()
            if not run or run["status"] != "testing":
                raise ValueError("run no longer accepts specialist work")
        conn.execute(
            """INSERT INTO agent_jobs(id,run_id,role,task,process,status)
               VALUES (%s,%s,%s,%s,%s,'running')""",
            (job_id, run_id, role, task, f"{role}-agent:8000/run"),
        )
        audit(conn, run_id, "agent_job_started", {"job_id": job_id, "role": role, "task": task})
    return job_id


def finish_agent_job(job_id: str, status: str, error: str | None = None):
    if status not in ("completed", "failed"):
        raise ValueError("invalid agent job status")
    with connection() as conn:
        row = conn.execute(
            """UPDATE agent_jobs SET status=%s,error=%s,completed_at=now()
               WHERE id=%s AND status='running' RETURNING run_id,role""",
            (status, error, job_id),
        ).fetchone()
        if row:
            audit(conn, row["run_id"], "agent_job_finished", {
                "job_id": job_id, "role": row["role"], "status": status,
            })


def list_agent_jobs(chat_id: str) -> list[dict]:
    with connection() as conn:
        rows = conn.execute(
            """SELECT j.* FROM agent_jobs j JOIN runs r ON r.id=j.run_id
               WHERE r.chat_id=%s ORDER BY j.started_at DESC LIMIT 50""",
            (chat_id,),
        ).fetchall()
        return [_clean(row) for row in rows]


def get_agent_job(job_id: str, chat_id: str) -> dict | None:
    with connection() as conn:
        row = conn.execute(
            """SELECT j.* FROM agent_jobs j JOIN runs r ON r.id=j.run_id
               WHERE j.id=%s AND r.chat_id=%s""",
            (job_id, chat_id),
        ).fetchone()
        return _clean(row) if row else None


def update_run(run_id: str, **fields):
    if not fields:
        return get_run(run_id)
    fields["updated_at"] = datetime.utcnow()
    assignments = ",".join(f"{key}=%({key})s" for key in fields)
    fields["id"] = run_id
    with connection() as conn:
        conn.execute(f"UPDATE runs SET {assignments} WHERE id=%(id)s", fields)
        if "status" in fields:
            audit(conn, run_id, "status_changed", {"status": fields["status"]})
    return get_run(run_id)


def start_dispatch(run_id: str) -> bool:
    with connection() as conn:
        row = conn.execute(
            """UPDATE runs SET status='testing',updated_at=now()
               WHERE id=%s AND status='planned' AND archived_at IS NULL
               RETURNING id""",
            (run_id,),
        ).fetchone()
        if row:
            audit(conn, run_id, "status_changed", {"status": "testing"})
        return row is not None


def request_run_control(run_id: str, action: str) -> dict | None:
    if action not in ("pause", "cancel"):
        raise ValueError("invalid run control action")
    with connection() as conn:
        run = conn.execute(
            "SELECT status,archived_at FROM runs WHERE id=%s FOR UPDATE", (run_id,)
        ).fetchone()
        if not run:
            return None
        current = run["status"]
        if run["archived_at"] is not None:
            return None
        active_job = conn.execute(
            """SELECT 1 FROM agent_jobs
               WHERE run_id=%s AND task='execute' AND status='running' LIMIT 1""",
            (run_id,),
        ).fetchone()
        if action == "pause":
            transitions = {
                "planned": "paused",
                "testing": "pause_requested" if active_job else "paused",
                "pause_requested": "pause_requested",
                "paused": "paused",
            }
        else:
            transitions = {
                "planned": "cancelled",
                "testing": "cancel_requested" if active_job else "cancelled",
                "pause_requested": "cancel_requested",
                "cancel_requested": "cancel_requested",
                "paused": "cancelled",
                "cancelled": "cancelled",
            }
        target = transitions.get(current)
        if target is None:
            return None
        if target != current:
            conn.execute(
                "UPDATE runs SET status=%s,updated_at=now() WHERE id=%s",
                (target, run_id),
            )
            audit(conn, run_id, f"run_{target}", {"requested_action": action})
        return {"status": target, "changed": target != current}


def apply_requested_run_control(run_id: str) -> str | None:
    with connection() as conn:
        run = conn.execute("SELECT status FROM runs WHERE id=%s FOR UPDATE", (run_id,)).fetchone()
        if not run:
            return None
        target = {"pause_requested": "paused", "cancel_requested": "cancelled"}.get(run["status"])
        if target:
            conn.execute(
                "UPDATE runs SET status=%s,updated_at=now() WHERE id=%s",
                (target, run_id),
            )
            audit(conn, run_id, f"run_{target}", {"applied_at_workstream_boundary": True})
            return target
        return run["status"]


def resume_run(run_id: str) -> bool:
    with connection() as conn:
        row = conn.execute(
            """UPDATE runs SET status='ready',updated_at=now()
               WHERE id=%s AND status='paused' AND archived_at IS NULL
               RETURNING id""",
            (run_id,),
        ).fetchone()
        if row:
            audit(conn, run_id, "run_resumed", {"requires_explicit_dispatch": True})
        return row is not None


def completed_workstreams(run_id: str) -> set[str]:
    with connection() as conn:
        rows = conn.execute(
            """SELECT DISTINCT role FROM agent_jobs
               WHERE run_id=%s AND task='execute' AND status='completed'
                 AND role IN ('recon','webapp','browser','lateral')""",
            (run_id,),
        ).fetchall()
    return {row["role"] for row in rows}


def finish_dispatch(run_id: str, status: str) -> bool:
    if status not in ("test_failed", "no_findings"):
        raise ValueError("invalid dispatch completion status")
    with connection() as conn:
        row = conn.execute(
            """UPDATE runs SET status=%s,updated_at=now()
               WHERE id=%s AND status='testing' RETURNING id""",
            (status, run_id),
        ).fetchone()
        if row:
            audit(conn, run_id, "status_changed", {"status": status})
        return row is not None


def begin_validation(run_id: str) -> str | None:
    with connection() as conn:
        row = conn.execute(
            """UPDATE runs SET status='validating',updated_at=now()
               WHERE id=%s AND status='testing' RETURNING status""",
            (run_id,),
        ).fetchone()
        if row:
            audit(conn, run_id, "status_changed", {"status": "validating"})
            return row["status"]
        current = conn.execute("SELECT status FROM runs WHERE id=%s", (run_id,)).fetchone()
        return current["status"] if current else None


def archive_run(run_id: str) -> bool:
    terminal_statuses = ("test_failed", "no_findings", "rejected", "submitted", "cancelled")
    with connection() as conn:
        run = conn.execute(
            "SELECT status,archived_at FROM runs WHERE id=%s FOR UPDATE", (run_id,)
        ).fetchone()
        if not run or run["status"] not in terminal_statuses or run["archived_at"] is not None:
            return False
        active_job = conn.execute(
            "SELECT 1 FROM agent_jobs WHERE run_id=%s AND status='running' LIMIT 1", (run_id,)
        ).fetchone()
        if active_job:
            return False
        conn.execute("UPDATE runs SET archived_at=now(),updated_at=now() WHERE id=%s", (run_id,))
        audit(conn, run_id, "run_archived")
        return True


def restore_run(run_id: str) -> bool:
    with connection() as conn:
        row = conn.execute(
            """UPDATE runs SET archived_at=NULL,updated_at=now()
               WHERE id=%s AND archived_at IS NOT NULL RETURNING id""",
            (run_id,),
        ).fetchone()
        if row:
            audit(conn, run_id, "run_restored")
        return row is not None


def add_assets(run_id: str, role: str, assets: list[dict]) -> int:
    count = 0
    with connection() as conn:
        for asset in assets:
            asset_id = str(uuid.uuid4())
            result = conn.execute(
                """INSERT INTO assets(id,run_id,type,value,metadata) VALUES (%s,%s,%s,%s,%s)
                   ON CONFLICT(run_id,value) DO NOTHING""",
                (asset_id, run_id, asset["type"], asset["value"], Jsonb(asset.get("metadata", {}))),
            )
            count += result.rowcount
        audit(conn, run_id, "assets_added", {"role": role, "count": count})
    return count


def count_assets(run_id: str) -> int:
    with connection() as conn:
        return conn.execute("SELECT count(*) AS count FROM assets WHERE run_id=%s", (run_id,)).fetchone()["count"]


def add_findings(run_id: str, role: str, findings: list[dict]) -> list[str]:
    ids = []
    with connection() as conn:
        for finding in findings:
            finding_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO findings(id,run_id,source_role,title,asset,description,steps,evidence)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    finding_id, run_id, role, finding["title"], finding["asset"], finding["description"],
                    Jsonb(finding.get("steps", [])), Jsonb(finding.get("evidence", [])),
                ),
            )
            ids.append(finding_id)
        audit(conn, run_id, "findings_added", {"role": role, "finding_ids": ids})
    return ids


def list_findings(run_id: str, status: str | None = None) -> list[dict]:
    sql = "SELECT * FROM findings WHERE run_id=%s"
    params: list = [run_id]
    if status:
        sql += " AND status=%s"
        params.append(status)
    sql += " ORDER BY created_at,id"
    with connection() as conn:
        return [_clean(row) for row in conn.execute(sql, params).fetchall()]


def get_finding(run_id: str, finding_id: str) -> dict | None:
    with connection() as conn:
        row = conn.execute("SELECT * FROM findings WHERE run_id=%s AND id=%s", (run_id, finding_id)).fetchone()
        return _clean(row) if row else None


def set_validation(run_id: str, finding_id: str, status: str, confidence: float, notes: str):
    with connection() as conn:
        conn.execute(
            """UPDATE findings SET status=%s,confidence=%s,validator_notes=%s,updated_at=now()
               WHERE id=%s AND run_id=%s AND status='pending'""",
            (status, confidence, notes, finding_id, run_id),
        )
        audit(conn, run_id, "finding_validated", {"finding_id": finding_id, "status": status, "confidence": confidence})


def save_evidence(run_id: str, kind: str, path: str, metadata: dict | None = None) -> str:
    evidence_id = str(uuid.uuid4())
    with connection() as conn:
        conn.execute(
            "INSERT INTO evidence(id,run_id,kind,path,metadata) VALUES (%s,%s,%s,%s,%s)",
            (evidence_id, run_id, kind, path, Jsonb(metadata or {})),
        )
    return evidence_id


def get_evidence(run_id: str, evidence_ids: list[str]) -> list[dict]:
    if not evidence_ids:
        return []
    with connection() as conn:
        rows = conn.execute(
            "SELECT * FROM evidence WHERE run_id=%s AND id=ANY(%s)", (run_id, evidence_ids)
        ).fetchall()
        return [_clean(row) for row in rows]


def save_reports(run_id: str, reports: list[dict], challenge: str):
    with connection() as conn:
        for report in reports:
            result = conn.execute(
                """UPDATE findings SET report=%s,updated_at=now()
                   WHERE id=%s AND run_id=%s AND status='validated' AND confidence>=0.85""",
                (Jsonb(report), report["finding_id"], run_id),
            )
            if result.rowcount != 1:
                raise ValueError("reporter returned an unknown or unvalidated finding")
        conn.execute(
            "UPDATE runs SET status='awaiting_approval',approval_challenge=%s,updated_at=now() WHERE id=%s",
            (challenge, run_id),
        )
        audit(conn, run_id, "reports_drafted", {"finding_ids": [r["finding_id"] for r in reports]})


def record_decision(run_id: str, approved: bool, feedback: str = ""):
    status = "approved" if approved else "rejected"
    with connection() as conn:
        conn.execute("UPDATE runs SET status=%s,updated_at=now() WHERE id=%s", (status, run_id))
        audit(conn, run_id, "human_rejected" if not approved else "human_approved", {"feedback": feedback})


def begin_submission(run_id: str) -> bool:
    with connection() as conn:
        result = conn.execute(
            "UPDATE runs SET status='submitting',updated_at=now() WHERE id=%s AND status='approved'", (run_id,)
        )
        return result.rowcount == 1


def mark_submitted(run_id: str, finding_id: str, external_id: str, complete: bool):
    with connection() as conn:
        conn.execute("UPDATE findings SET external_id=%s,updated_at=now() WHERE id=%s", (external_id, finding_id))
        if complete:
            conn.execute("UPDATE runs SET status='submitted',updated_at=now() WHERE id=%s", (run_id,))
        audit(conn, run_id, "report_submitted", {"finding_id": finding_id, "external_id": external_id})


def add_validation_evidence(finding_id: str, evidence_ids: list[str]):
    if not evidence_ids:
        return
    with connection() as conn:
        row = conn.execute("SELECT evidence FROM findings WHERE id=%s", (finding_id,)).fetchone()
        combined = list(dict.fromkeys((row["evidence"] or []) + evidence_ids))
        conn.execute("UPDATE findings SET evidence=%s WHERE id=%s", (Jsonb(combined), finding_id))


def rejection_feedback(run_id: str) -> list[dict]:
    with connection() as conn:
        return conn.execute(
            "SELECT event,data,created_at FROM audit_log WHERE run_id=%s AND event='human_rejected' ORDER BY id", (run_id,)
        ).fetchall()


def dumps(value) -> str:
    return json.dumps(_clean(value), separators=(",", ":"))
