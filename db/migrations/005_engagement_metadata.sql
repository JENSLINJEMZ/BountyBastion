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

ALTER TABLE runs
    ADD COLUMN IF NOT EXISTS category TEXT NOT NULL DEFAULT 'bug_bounty'
        CHECK (category IN ('bug_bounty', 'owned_lab', 'internal_review')),
    ADD COLUMN IF NOT EXISTS template_id TEXT
        REFERENCES engagement_templates(id) ON DELETE SET NULL;

UPDATE runs
SET category='owned_lab',template_id='owned-lab'
WHERE platform='lab' AND template_id IS NULL;

UPDATE runs
SET template_id='standard-web'
WHERE platform<>'lab' AND template_id IS NULL;

CREATE TABLE IF NOT EXISTS run_relations (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    related_run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL CHECK (relation_type IN ('related_to', 'follow_up_of')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, related_run_id, relation_type),
    CHECK (run_id <> related_run_id)
);

CREATE INDEX IF NOT EXISTS run_relations_related ON run_relations(related_run_id);
