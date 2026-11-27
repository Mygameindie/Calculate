-- Customer & order sync server, initial schema (PostgreSQL)
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)
-- @@
CREATE TABLE counters (name TEXT PRIMARY KEY, value BIGINT NOT NULL)
-- @@
CREATE TABLE users (
    id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, display_name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK (role IN ('admin','manager','sales','viewer')),
    active INTEGER NOT NULL DEFAULT 1, failed_logins INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)
-- @@
CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
    device_id TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
    last_used_at TEXT, revoked_at TEXT)
-- @@
CREATE TABLE records (
    entity TEXT NOT NULL, id TEXT NOT NULL, revision BIGINT NOT NULL, seq BIGINT NOT NULL,
    data TEXT NOT NULL, hash TEXT NOT NULL, created_at TEXT NOT NULL, created_by TEXT NOT NULL,
    updated_at TEXT NOT NULL, updated_by TEXT NOT NULL, PRIMARY KEY (entity, id))
-- @@
CREATE UNIQUE INDEX ix_records_seq ON records(seq)
-- @@
CREATE TABLE processed_ops (
    op_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, device_id TEXT NOT NULL DEFAULT '',
    entity TEXT NOT NULL, record_id TEXT NOT NULL, status TEXT NOT NULL, result TEXT NOT NULL,
    created_at TEXT NOT NULL)
-- @@
CREATE TABLE audit_log (
    id BIGSERIAL PRIMARY KEY, ts TEXT NOT NULL, user_id TEXT NOT NULL,
    username TEXT NOT NULL, device_id TEXT NOT NULL DEFAULT '', action TEXT NOT NULL,
    entity TEXT NOT NULL DEFAULT '', record_id TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT '{}', prev_hash TEXT NOT NULL, hash TEXT NOT NULL)
-- @@
CREATE INDEX ix_audit_record ON audit_log(entity, record_id)
-- @@
CREATE FUNCTION audit_append_only() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'audit log is append-only';
END;
$$ LANGUAGE plpgsql
-- @@
CREATE TRIGGER audit_no_change BEFORE UPDATE OR DELETE ON audit_log
FOR EACH ROW EXECUTE FUNCTION audit_append_only()
