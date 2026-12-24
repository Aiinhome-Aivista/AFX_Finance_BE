-- =====================================================================================================================
-- AgentForgeX Finance: ADMIN PANEL database changes (MySQL / MariaDB)          single file, MANUAL EXECUTION ONLY
-- =====================================================================================================================
-- * The application and the project's migrate.py runner NEVER execute this file (it lives in its own sub-folder on purpose:
--   migrate.py only reads migrations/*.sql and its --reset option drops every table).
-- * Run it ONCE, top to bottom, by the database administrator, after taking a backup:
--       mysqldump -h <host> -u <user> -p <database> > backup_before_admin_panel.sql
--       mysql     -h <host> -u <user> -p <database> < migrations/admin_panel/admin_panel_schema.sql
-- * ArangoDB: NO change. (Workspace graph versions live in MySQL; ArangoDB only holds the read-only KG 0 reference and the
--   per-workspace telemetry_<slug> collections, which the application cleans only on an explicit PERMANENT workspace delete.)
-- * Existing rows and data stay untouched. The only data statement is one back-fill (section 2) that records the publisher of
--   workspaces that are already published.
-- * Requires: 002_roles_and_subscriptions.sql (users.role) and 006_company_profile_and_workspace_kg.sql (custom_finance_models).
-- * The first administrator is created by hand at the very end (section 6), never by the application.
-- =====================================================================================================================


-- ---------------------------------------------------------------------------------------------------------------------
-- 1. USERS: the 'admin' role and an account status                                     (affects table: users)
--    status: active -> normal; deactivated -> cannot sign in, data kept; deleted -> removed from the app, row + audit trail kept.
--    Registration still only accepts data_architect / data_analyst, so nobody can self-register as admin.
-- ---------------------------------------------------------------------------------------------------------------------
ALTER TABLE users
  MODIFY COLUMN role ENUM('data_architect','data_analyst','admin') NOT NULL DEFAULT 'data_architect',
  ADD COLUMN status ENUM('active','deactivated','deleted') NOT NULL DEFAULT 'active' AFTER role,
  ADD COLUMN status_changed_at TIMESTAMP NULL AFTER status,
  ADD COLUMN status_changed_by BIGINT UNSIGNED NULL AFTER status_changed_at,
  ADD KEY ix_users_role_status (role, status),
  ADD KEY ix_users_created (created_at);


-- ---------------------------------------------------------------------------------------------------------------------
-- 2. WORKSPACES: archive / soft delete / unpublish markers                      (affects table: custom_finance_models)
--    archived_*   : workspace hidden from everyone, restorable.      deleted_*    : soft delete (default delete), restorable.
--    unpublished_*: a published model withdrawn from analysts.       published_by : who published it.
-- ---------------------------------------------------------------------------------------------------------------------
ALTER TABLE custom_finance_models
  ADD COLUMN archived_at TIMESTAMP NULL,
  ADD COLUMN archived_by BIGINT UNSIGNED NULL,
  ADD COLUMN deleted_at TIMESTAMP NULL,
  ADD COLUMN deleted_by BIGINT UNSIGNED NULL,
  ADD COLUMN unpublished_at TIMESTAMP NULL,
  ADD COLUMN unpublished_by BIGINT UNSIGNED NULL,
  ADD COLUMN published_by BIGINT UNSIGNED NULL,
  ADD KEY ix_cfm_lifecycle (status, archived_at, deleted_at),
  ADD KEY ix_cfm_workflow (workflow_id);

-- Back-fill: the application has only ever let the creator publish, so the publisher of an existing published workspace is its creator.
UPDATE custom_finance_models
   SET published_by = user_id
 WHERE (status = 'PUBLISHED' OR published_at IS NOT NULL) AND published_by IS NULL;


-- ---------------------------------------------------------------------------------------------------------------------
-- 3. AUTHORISED ARCHITECTS per workspace                                          (new table: workspace_architects)
--    Lets the admin give additional Data Architects access to a workspace (and take it away). Narrowing architect access to
--    "authorised workspaces only" is OFF until the admin turns it on in Admin Settings (section 5).
-- ---------------------------------------------------------------------------------------------------------------------
CREATE TABLE workspace_architects (
  workspace_id BIGINT UNSIGNED NOT NULL,
  user_id BIGINT UNSIGNED NOT NULL,
  granted_by BIGINT UNSIGNED NOT NULL,
  granted_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (workspace_id, user_id),
  KEY ix_wa_user (user_id),
  CONSTRAINT fk_wa_ws FOREIGN KEY (workspace_id) REFERENCES custom_finance_models(id) ON DELETE CASCADE,
  CONSTRAINT fk_wa_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;


-- ---------------------------------------------------------------------------------------------------------------------
-- 4. MODEL ASSIGNMENTS: published models assigned to Data Analysts, with full history      (new table: model_assignments)
--    A row is never deleted when access is removed: it is REVOKED (revoked_at set), so the assignment history stays.
--    active_key is 1 while the assignment is active and NULL once revoked, so UNIQUE(workspace, analyst, active_key) forbids a
--    duplicate ACTIVE assignment but still allows assigning the same model again after a revoke.
-- ---------------------------------------------------------------------------------------------------------------------
CREATE TABLE model_assignments (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  workspace_id BIGINT UNSIGNED NOT NULL,
  analyst_user_id BIGINT UNSIGNED NOT NULL,
  assigned_by BIGINT UNSIGNED NOT NULL,
  assigned_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  revoked_at TIMESTAMP NULL,
  revoked_by BIGINT UNSIGNED NULL,
  active_key TINYINT AS (IF(revoked_at IS NULL, 1, NULL)) STORED,
  UNIQUE KEY uq_assignment_active (workspace_id, analyst_user_id, active_key),
  KEY ix_ma_analyst (analyst_user_id, revoked_at),
  KEY ix_ma_ws (workspace_id, revoked_at),
  CONSTRAINT fk_ma_ws FOREIGN KEY (workspace_id) REFERENCES custom_finance_models(id) ON DELETE RESTRICT,
  CONSTRAINT fk_ma_analyst FOREIGN KEY (analyst_user_id) REFERENCES users(id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;


-- ---------------------------------------------------------------------------------------------------------------------
-- 5. ADMIN SETTINGS (new table: admin_settings) and the two enforcement switches, both OFF = today's behaviour is preserved:
--    analyst_assignment_enforced     off: analysts still see every published model. on: only models assigned to them.
--    architect_workspace_restriction off: architects keep today's access. on: only their own / authorised workspaces.
-- ---------------------------------------------------------------------------------------------------------------------
CREATE TABLE admin_settings (
  setting_key VARCHAR(64) NOT NULL PRIMARY KEY,
  setting_value JSON NOT NULL,
  updated_by BIGINT UNSIGNED NULL,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT INTO admin_settings(setting_key, setting_value) VALUES
  ('analyst_assignment_enforced', JSON_OBJECT('enabled', false)),
  ('architect_workspace_restriction', JSON_OBJECT('enabled', false));


-- ---------------------------------------------------------------------------------------------------------------------
-- 6. AUDIT LOG: actor role + outcome, and the indexes the audit viewer filters on                (affects table: audit_logs)
--    Existing rows: actor_role stays NULL, status becomes 'success'.
-- ---------------------------------------------------------------------------------------------------------------------
ALTER TABLE audit_logs
  ADD COLUMN actor_role VARCHAR(24) NULL AFTER user_id,
  ADD COLUMN status ENUM('success','failed','pending') NOT NULL DEFAULT 'success' AFTER entity_id,
  ADD KEY ix_audit_action (action, created_at),
  ADD KEY ix_audit_entity (entity_type, entity_id),
  ADD KEY ix_audit_created (created_at);


-- ---------------------------------------------------------------------------------------------------------------------
-- 6b. LLM CONNECTIONS: one row per connection (new table: llm_connections), managed from Admin Panel > LLM Configuration.
--     LLM settings are NO LONGER read from .env: the application loads the ACTIVE row at start-up and whenever one is saved/activated.
--     api_key_enc holds the API key ENCRYPTED by the application (never plain text, never returned by the API).
--     active_key is 1 for the active row and NULL otherwise, so UNIQUE(active_key) allows at most ONE active connection.
--     After applying this section, add your connection(s) in the Admin Panel and activate one; with none active the app runs
--     without an LLM (rule-based fallback).
-- ---------------------------------------------------------------------------------------------------------------------
CREATE TABLE llm_connections (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(80) NOT NULL,
  mode VARCHAR(16) NOT NULL DEFAULT 'local',
  provider VARCHAR(32) NOT NULL,
  model VARCHAR(200) NOT NULL DEFAULT '',
  base_url VARCHAR(500) NOT NULL DEFAULT '',
  api_key_enc TEXT NULL,
  timeout_seconds INT UNSIGNED NOT NULL DEFAULT 180,
  is_active TINYINT(1) NOT NULL DEFAULT 0,
  active_key TINYINT AS (IF(is_active = 1, 1, NULL)) STORED,
  created_by BIGINT UNSIGNED NULL,
  updated_by BIGINT UNSIGNED NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_llm_conn_name (name),
  UNIQUE KEY uq_llm_conn_active (active_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;


-- ---------------------------------------------------------------------------------------------------------------------
-- 7. FIRST ADMINISTRATOR: run by hand, once, for the account that should administer the platform.
--    (Left commented so that running this whole file never promotes anyone by accident.)
-- ---------------------------------------------------------------------------------------------------------------------
-- UPDATE users SET role = 'admin' WHERE email = '<the administrator account email>';


-- ---------------------------------------------------------------------------------------------------------------------
-- 8. OPTIONAL: make audit_logs append-only at database level. Run SEPARATELY with the mysql client (it uses DELIMITER).
--    Needs the TRIGGER privilege (and, with binary logging on, log_bin_trust_function_creators or SUPER). The application never
--    updates or deletes audit rows either way.
-- ---------------------------------------------------------------------------------------------------------------------
-- DELIMITER $$
-- CREATE TRIGGER trg_audit_logs_bu BEFORE UPDATE ON audit_logs FOR EACH ROW
-- BEGIN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit_logs is append-only'; END$$
-- CREATE TRIGGER trg_audit_logs_bd BEFORE DELETE ON audit_logs FOR EACH ROW
-- BEGIN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit_logs is append-only'; END$$
-- DELIMITER ;


-- ---------------------------------------------------------------------------------------------------------------------
-- 9. VERIFY after running (each should return a row / the new column):
-- ---------------------------------------------------------------------------------------------------------------------
-- SHOW COLUMNS FROM users LIKE 'status';                       SHOW COLUMNS FROM users LIKE 'role';   -- enum has 'admin'
-- SHOW COLUMNS FROM custom_finance_models LIKE 'archived_at';  SHOW TABLES LIKE 'model_assignments';
-- SHOW TABLES LIKE 'workspace_architects';                     SELECT * FROM admin_settings;
-- SHOW COLUMNS FROM audit_logs LIKE 'actor_role';          SHOW TABLES LIKE 'llm_connections';


-- ---------------------------------------------------------------------------------------------------------------------
-- 10. ROLLBACK (manual; run in this order, only if you must undo the Admin Panel schema; restoring the backup is safer).
--     Rolling back section 4 deletes the assignment history. Step "users" fails while any user still has role 'admin'.
-- ---------------------------------------------------------------------------------------------------------------------
-- DROP TRIGGER IF EXISTS trg_audit_logs_bu;  DROP TRIGGER IF EXISTS trg_audit_logs_bd;
-- ALTER TABLE audit_logs DROP KEY ix_audit_action, DROP KEY ix_audit_entity, DROP KEY ix_audit_created, DROP COLUMN status, DROP COLUMN actor_role;
-- DROP TABLE IF EXISTS llm_connections;   -- deletes the saved LLM connections (the app then runs without an LLM)
-- DROP TABLE IF EXISTS admin_settings;
-- DROP TABLE IF EXISTS model_assignments;
-- DROP TABLE IF EXISTS workspace_architects;
-- ALTER TABLE custom_finance_models DROP KEY ix_cfm_lifecycle, DROP KEY ix_cfm_workflow,
--   DROP COLUMN archived_at, DROP COLUMN archived_by, DROP COLUMN deleted_at, DROP COLUMN deleted_by,
--   DROP COLUMN unpublished_at, DROP COLUMN unpublished_by, DROP COLUMN published_by;
-- ALTER TABLE users DROP KEY ix_users_role_status, DROP KEY ix_users_created,
--   DROP COLUMN status_changed_by, DROP COLUMN status_changed_at, DROP COLUMN status,
--   MODIFY COLUMN role ENUM('data_architect','data_analyst') NOT NULL DEFAULT 'data_architect';
