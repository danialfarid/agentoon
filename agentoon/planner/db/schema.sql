-- Multi-user auth / tenancy / sharing / audit. All here (not Parquet) because
-- this data is small, hot, write-heavy, and needs joins / UNIQUE / transactions
-- / instant revocation. Hierarchy: Team -> Project -> Card (a Team is the tenant;
-- the Org tier is deliberately deferred). See multiuser-design-v3.md.

-- ---------- identity ----------
CREATE TABLE IF NOT EXISTS users (
  user_id       TEXT PRIMARY KEY,
  email         TEXT NOT NULL,
  display_name  TEXT,
  password_hash TEXT,                              -- NULL for SSO-only accounts
  auth_provider TEXT NOT NULL DEFAULT 'local',     -- 'local' | 'google' | 'saml' | 'scim'
  avatar_color  TEXT,
  is_active     INTEGER NOT NULL DEFAULT 1,        -- 0 => ALL sessions rejected at resolution
  created_est   TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_users_email ON users(lower(email));

-- THE SSO JOIN KEY. (provider, external_id) -> user_id. NEVER match on email.
CREATE TABLE IF NOT EXISTS external_identities (
  provider     TEXT NOT NULL,
  external_id  TEXT NOT NULL,
  user_id      TEXT NOT NULL REFERENCES users(user_id),
  PRIMARY KEY (provider, external_id)
);

CREATE TABLE IF NOT EXISTS sessions (
  token_hash           TEXT PRIMARY KEY,           -- sha256(cookie value)
  user_id              TEXT NOT NULL REFERENCES users(user_id),
  csrf_token           TEXT NOT NULL,
  created_est          TEXT NOT NULL,
  idle_expires_est     TEXT NOT NULL,              -- sliding
  absolute_expires_est TEXT NOT NULL,              -- HARD cap, never extended
  last_seen_est        TEXT
);
CREATE INDEX IF NOT EXISTS ix_sessions_user ON sessions(user_id);

-- ---------- tenancy: Team -> Project ----------
CREATE TABLE IF NOT EXISTS teams (
  team_id     TEXT PRIMARY KEY,
  name        TEXT NOT NULL,
  created_by  TEXT NOT NULL REFERENCES users(user_id),
  created_est TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS team_domains (
  team_id  TEXT NOT NULL REFERENCES teams(team_id),
  domain   TEXT NOT NULL,
  verified INTEGER NOT NULL DEFAULT 0,
  policy   TEXT NOT NULL DEFAULT 'offer' CHECK (policy IN ('offer','auto_join')),
  PRIMARY KEY (team_id, domain)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_team_domains_domain ON team_domains(lower(domain)) WHERE verified = 1;

CREATE TABLE IF NOT EXISTS team_members (
  team_id   TEXT NOT NULL REFERENCES teams(team_id),
  user_id   TEXT NOT NULL REFERENCES users(user_id),
  role      TEXT NOT NULL CHECK (role IN ('admin','editor','viewer')),
  state     TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active','removed')),
  added_est TEXT NOT NULL,
  PRIMARY KEY (team_id, user_id)
);
CREATE INDEX IF NOT EXISTS ix_team_members_user ON team_members(user_id, state);

CREATE TABLE IF NOT EXISTS projects (
  project_id          TEXT PRIMARY KEY,
  team_id             TEXT NOT NULL REFERENCES teams(team_id),
  name                TEXT NOT NULL,
  visibility          TEXT NOT NULL DEFAULT 'team'
                      CHECK (visibility IN ('company','team','private')),
  default_member_role TEXT NOT NULL DEFAULT 'editor'
                      CHECK (default_member_role IN ('editor','viewer')),
  company_edit        INTEGER NOT NULL DEFAULT 0,
  state               TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active','archived')),
  created_by          TEXT NOT NULL REFERENCES users(user_id),
  created_est         TEXT NOT NULL,
  -- INVARIANT: private => company_edit MUST be 0 (the carve-out the model relies on)
  CHECK (NOT (visibility = 'private' AND company_edit = 1))
);
CREATE INDEX IF NOT EXISTS ix_projects_team ON projects(team_id, state);

-- ---------- the ONE sharing primitive (OpenFGA-tuple-shaped, allow-only) ----------
CREATE TABLE IF NOT EXISTS grants (
  grant_id      TEXT PRIMARY KEY,                  -- random uuid (NOT content-derived -> no existence oracle)
  resource_type TEXT NOT NULL CHECK (resource_type IN ('project','card')),
  resource_id   TEXT NOT NULL,
  subject_type  TEXT NOT NULL CHECK (subject_type IN ('user','team')),
  subject_id    TEXT NOT NULL,
  level         TEXT NOT NULL CHECK (level IN ('VIEW','EDIT','ADMIN')),
  state         TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active','revoked')),
  granted_by    TEXT NOT NULL REFERENCES users(user_id),
  granted_est   TEXT NOT NULL,
  UNIQUE (resource_type, resource_id, subject_type, subject_id)
);
CREATE INDEX IF NOT EXISTS ix_grants_resource ON grants(resource_type, resource_id, state);
CREATE INDEX IF NOT EXISTS ix_grants_subject  ON grants(subject_type, subject_id, state);

-- ---------- append-only audit log (ONE log for everything) ----------
CREATE TABLE IF NOT EXISTS events (
  event_id            TEXT PRIMARY KEY,
  seq                 INTEGER NOT NULL,            -- per-TEAM monotonic, gap-free
  team_id             TEXT NOT NULL,
  actor_id            TEXT NOT NULL,
  status              TEXT NOT NULL DEFAULT 'committed' CHECK (status IN ('pending','committed')),
  action_type         TEXT NOT NULL,
  target_type         TEXT NOT NULL,
  target_id           TEXT NOT NULL,
  target_version_id   TEXT,
  prev_version_id     TEXT,
  summary             TEXT,
  detail_json         TEXT,
  justification       TEXT,
  reverts_event_id    TEXT,
  snapshot_hash       TEXT,
  created_est         TEXT NOT NULL,
  prev_hash           TEXT,                         -- INERT in v1; chain-ready
  curr_hash           TEXT,                         -- INERT in v1; HMAC turned on with a 2nd admin
  hash_schema_version INTEGER NOT NULL DEFAULT 1,
  UNIQUE (team_id, seq)
);
CREATE INDEX IF NOT EXISTS ix_events_target ON events(team_id, target_type, target_id, seq);

CREATE TABLE IF NOT EXISTS audit_seq (
  team_id  TEXT PRIMARY KEY,
  next_seq INTEGER NOT NULL
);

-- ---------- cards (the planner items — migrated off Parquet) ----------
-- project_id is the authority anchor (nullable until enforcement; no FK yet so
-- single-user/pre-backfill rows are legal). dates/timestamps stored as TEXT ISO.
CREATE TABLE IF NOT EXISTS cards (
  id               TEXT PRIMARY KEY,
  project_id       TEXT,
  created_by       TEXT,
  title            TEXT,
  status           TEXT,
  status_code      INTEGER,
  priority         TEXT,
  effort           INTEGER,
  effort_done      INTEGER,
  impact           INTEGER,
  priority_level   INTEGER,
  score            INTEGER,
  eta_date         TEXT,
  started_date     TEXT,
  done_date        TEXT,
  progress_pct     INTEGER,
  parent_id        TEXT,
  sprint           INTEGER,
  blocked_by       TEXT,
  blocked_note     TEXT,
  depends_on       TEXT,
  tags             TEXT,
  sources          TEXT,
  summary          TEXT,
  notes            TEXT,
  created_est      TEXT,
  last_updated_est TEXT
);
CREATE INDEX IF NOT EXISTS ix_cards_project ON cards(project_id);
CREATE INDEX IF NOT EXISTS ix_cards_status ON cards(status);
CREATE INDEX IF NOT EXISTS ix_cards_parent ON cards(parent_id);

-- append-only version history; vseq is a global, collision-free, monotonic order
-- (replaces the wall-clock version_est PK). version_id is the stable pointer the
-- audit log references.
CREATE TABLE IF NOT EXISTS card_versions (
  vseq           INTEGER PRIMARY KEY AUTOINCREMENT,
  id             TEXT NOT NULL,
  version_id     TEXT NOT NULL,
  version_est    TEXT,
  project_id     TEXT,
  created_by     TEXT,
  edited_by      TEXT,
  title          TEXT,
  status         TEXT,
  priority       TEXT,
  effort         INTEGER,
  effort_done    INTEGER,
  impact         INTEGER,
  priority_level INTEGER,
  score          INTEGER,
  eta_date       TEXT,
  started_date   TEXT,
  done_date      TEXT,
  progress_pct   INTEGER,
  parent_id      TEXT,
  sprint         INTEGER,
  blocked_by     TEXT,
  blocked_note   TEXT,
  depends_on     TEXT,
  tags           TEXT,
  sources        TEXT,
  summary        TEXT,
  notes          TEXT,
  UNIQUE (id, version_id)
);
CREATE INDEX IF NOT EXISTS ix_card_versions_id ON card_versions(id, vseq);

-- ---------- comments (append-only) ----------
CREATE TABLE IF NOT EXISTS comments (
  item_id        TEXT NOT NULL,
  comment_est    TEXT NOT NULL,
  body           TEXT NOT NULL,
  author_user_id TEXT,
  PRIMARY KEY (item_id, comment_est)
);
CREATE INDEX IF NOT EXISTS ix_comments_item ON comments(item_id, comment_est);

-- ---------- sprints (team-scoped cadence) ----------
CREATE TABLE IF NOT EXISTS sprints (
  team_id          TEXT NOT NULL DEFAULT 'default',
  sprint_num       INTEGER NOT NULL,
  start_date       TEXT NOT NULL,
  end_date         TEXT NOT NULL,
  state            TEXT,
  length_weeks     INTEGER,
  label            TEXT,
  last_updated_est TEXT,
  PRIMARY KEY (team_id, sprint_num)
);

-- ---------- assignment (ORTHOGONAL to permission; confers NO access) ----------
CREATE TABLE IF NOT EXISTS assignments (
  item_id      TEXT NOT NULL,
  user_id      TEXT NOT NULL REFERENCES users(user_id),
  assigned_by  TEXT NOT NULL REFERENCES users(user_id),
  assigned_est TEXT NOT NULL,
  PRIMARY KEY (item_id, user_id)
);
CREATE INDEX IF NOT EXISTS ix_assignments_user ON assignments(user_id);
