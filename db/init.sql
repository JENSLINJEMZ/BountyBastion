CREATE TABLE IF NOT EXISTS engagement_templates (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL CHECK (category IN ('bug_bounty', 'owned_lab', 'internal_review')),
    description TEXT NOT NULL DEFAULT '',
    built_in BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO engagement_templates(id,name,category,description,built_in) VALUES
    ('standard-web','Standard web program','bug_bounty','Scope-first web engagement metadata; does not change planning or safety controls.',true),
    ('owned-lab','Owned lab','owned_lab','Explicitly allowlisted lab engagement metadata; external submission remains disabled.',true),
    ('internal-review','Internal review','internal_review','Authorized internal assessment metadata; scope and dispatch gates remain unchanged.',true)
ON CONFLICT(id) DO NOTHING;

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    program_url TEXT NOT NULL,
    platform TEXT NOT NULL CHECK (platform IN ('hackerone', 'bugcrowd', 'intigriti', 'lab')),
    handle TEXT NOT NULL,
    scope_path TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    status TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'bug_bounty' CHECK (category IN ('bug_bounty', 'owned_lab', 'internal_review')),
    template_id TEXT REFERENCES engagement_templates(id) ON DELETE SET NULL,
    automation_confirmed BOOLEAN NOT NULL DEFAULT false,
    workstreams JSONB NOT NULL DEFAULT '{}'::jsonb,
    approval_challenge TEXT,
    archived_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS run_relations (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    related_run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL CHECK (relation_type IN ('related_to', 'follow_up_of')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, related_run_id, relation_type),
    CHECK (run_id <> related_run_id)
);

CREATE INDEX IF NOT EXISTS run_relations_related ON run_relations(related_run_id);

CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    type TEXT NOT NULL,
    value TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(run_id, value)
);

CREATE TABLE IF NOT EXISTS evidence (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS findings (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    source_role TEXT NOT NULL,
    title TEXT NOT NULL,
    asset TEXT NOT NULL,
    description TEXT NOT NULL,
    steps JSONB NOT NULL DEFAULT '[]'::jsonb,
    evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'validated', 'needs_review')),
    confidence DOUBLE PRECISION,
    validator_notes TEXT,
    report JSONB,
    external_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS findings_run_status ON findings(run_id, status);
CREATE INDEX IF NOT EXISTS evidence_run ON evidence(run_id);

CREATE TABLE IF NOT EXISTS agent_jobs (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    task TEXT NOT NULL,
    process TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
    error TEXT,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS agent_jobs_run_started ON agent_jobs(run_id, started_at DESC);

CREATE TABLE IF NOT EXISTS audit_log (
    id BIGSERIAL PRIMARY KEY,
    run_id TEXT REFERENCES runs(id) ON DELETE CASCADE,
    event TEXT NOT NULL,
    data JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
