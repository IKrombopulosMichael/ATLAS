-- ATLAS schema — single source of truth. Applied by core.db on first boot.
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER PRIMARY KEY,
    applied_at  TEXT NOT NULL
);

-- ---------------------------------------------------------------- conversations
CREATE TABLE IF NOT EXISTS conversations (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT 'New conversation',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    pinned      INTEGER NOT NULL DEFAULT 0,
    metadata    TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS messages (
    id               TEXT PRIMARY KEY,
    conversation_id  TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role             TEXT NOT NULL,                 -- system|user|assistant|tool
    content          TEXT NOT NULL DEFAULT '',
    name             TEXT,
    tool_calls       TEXT,                          -- JSON [{"id","name","arguments"}]
    tool_call_id     TEXT,
    model            TEXT,
    provider         TEXT,
    reasoning        TEXT,
    tokens_in        INTEGER DEFAULT 0,
    tokens_out       INTEGER DEFAULT 0,
    latency_ms       REAL,
    status           TEXT NOT NULL DEFAULT 'ok',   -- ok|error|cancelled
    error            TEXT,
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, created_at);

-- ---------------------------------------------------------------- providers
CREATE TABLE IF NOT EXISTS providers (
    name          TEXT PRIMARY KEY,
    kind          TEXT NOT NULL,                    -- openai_compatible|anthropic
    base_url      TEXT,
    key_env       TEXT,                             -- env var NAME only, never a value
    status        TEXT NOT NULL DEFAULT 'unknown',
    detail        TEXT DEFAULT '',
    last_check_at TEXT
);

CREATE TABLE IF NOT EXISTS models (
    id                TEXT PRIMARY KEY,             -- "<provider>/<model>"
    provider          TEXT NOT NULL REFERENCES providers(name),
    display_name      TEXT NOT NULL,
    context_length    INTEGER,
    modalities        TEXT NOT NULL DEFAULT '["text"]',
    supports_tools    INTEGER NOT NULL DEFAULT 0,
    supports_vision   INTEGER NOT NULL DEFAULT 0,
    supports_reasoning INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL DEFAULT 'unknown',
    latency_ms_ema    REAL,
    failure_count     INTEGER NOT NULL DEFAULT 0,
    source            TEXT NOT NULL DEFAULT 'discovery',
    extra             TEXT NOT NULL DEFAULT '{}',
    discovered_at     TEXT NOT NULL,
    last_seen_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_models_provider ON models(provider);

-- ---------------------------------------------------------------- memory
CREATE TABLE IF NOT EXISTS memories (
    id                TEXT PRIMARY KEY,
    category          TEXT NOT NULL,                -- working|episodic|semantic|procedural|project
    content           TEXT NOT NULL,
    epistemic_status  TEXT NOT NULL DEFAULT 'unknown',
    source            TEXT,
    confidence        REAL NOT NULL DEFAULT 0.5,
    tags              TEXT NOT NULL DEFAULT '[]',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    superseded_by     TEXT REFERENCES memories(id),
    deleted           INTEGER NOT NULL DEFAULT 0,
    extra             TEXT NOT NULL DEFAULT '{}'
);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    content, tags,
    content = 'memories', content_rowid = 'rowid'
);

CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memory_fts(rowid, content, tags) VALUES (new.rowid, new.content, new.tags);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, content, tags)
        VALUES ('delete', old.rowid, old.content, old.tags);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, content, tags)
        VALUES ('delete', old.rowid, old.content, old.tags);
    INSERT INTO memory_fts(rowid, content, tags) VALUES (new.rowid, new.content, new.tags);
END;

-- epistemic evidence: claims linked to sources
CREATE TABLE IF NOT EXISTS evidence (
    id           TEXT PRIMARY KEY,
    memory_id    TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    source_type  TEXT NOT NULL,                     -- url|file|conversation|tool_output|user
    source_ref   TEXT NOT NULL,
    quote        TEXT,
    retrieved_at TEXT NOT NULL
);

-- evaluations: quality reviews with mandatory rationale
CREATE TABLE IF NOT EXISTS evaluations (
    id           TEXT PRIMARY KEY,
    target_type  TEXT NOT NULL,                     -- task|memory|message
    target_id    TEXT NOT NULL,
    quality      TEXT NOT NULL,                     -- excellent|good|acceptable|poor|rejected
    rationale    TEXT NOT NULL,
    reviewer     TEXT,
    created_at   TEXT NOT NULL
);

-- ---------------------------------------------------------------- agents & tasks
CREATE TABLE IF NOT EXISTS tasks (
    id             TEXT PRIMARY KEY,
    title          TEXT NOT NULL,
    objective      TEXT NOT NULL,
    task_type      TEXT NOT NULL DEFAULT 'reasoning',
    depends_on     TEXT NOT NULL DEFAULT '[]',      -- JSON [task_id]
    paths_owned    TEXT NOT NULL DEFAULT '[]',      -- JSON [path]
    inputs         TEXT NOT NULL DEFAULT '{}',
    assigned_model TEXT,
    priority       INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL DEFAULT 'pending', -- pending|running|blocked|done|failed|cancelled
    result         TEXT,
    error          TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    started_at     TEXT,
    finished_at    TEXT
);

CREATE TABLE IF NOT EXISTS agents (
    id           TEXT PRIMARY KEY,
    agent_type   TEXT NOT NULL,
    model        TEXT,
    status       TEXT NOT NULL DEFAULT 'idle',      -- idle|running|done|failed
    current_task TEXT,
    spawned_at   TEXT NOT NULL,
    finished_at  TEXT
);

-- ---------------------------------------------------------------- tools & audit
CREATE TABLE IF NOT EXISTS audit_log (
    id            TEXT PRIMARY KEY,
    tool_name     TEXT NOT NULL,
    arguments     TEXT NOT NULL,
    arguments_sha TEXT,
    permission    TEXT NOT NULL,
    actor         TEXT NOT NULL,
    approved      TEXT,                             -- auto|approved|denied
    status        TEXT NOT NULL,                    -- ok|error|denied|cancelled
    result        TEXT,
    error         TEXT,
    duration_ms   REAL,
    request_id    TEXT,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log(created_at);

-- key/value settings (model preferences, permissions, routing policy)
CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,                       -- JSON
    updated_at TEXT NOT NULL
);

INSERT OR IGNORE INTO schema_version (version, applied_at) VALUES (1, strftime('%Y-%m-%dT%H:%M:%S','now'));