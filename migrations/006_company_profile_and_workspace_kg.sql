-- Company profile on users; client profile / knowledge-graph stages on workspaces (custom_finance_models).
-- custom_finance_models is created here if missing (its original migration is not in this folder).

CREATE TABLE IF NOT EXISTS custom_finance_models (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT UNSIGNED NOT NULL,
  workflow_id BIGINT UNSIGNED NULL,
  name VARCHAR(190) NOT NULL,
  slug VARCHAR(100) NOT NULL DEFAULT 'planning-budgeting-forecasting',
  domain_name VARCHAR(190) NOT NULL DEFAULT 'Planning, Budgeting and Forecasting',
  status ENUM('SAVED','PUBLISHED') NOT NULL DEFAULT 'SAVED',
  nodes_json LONGTEXT NULL,
  edges_json LONGTEXT NULL,
  published_at TIMESTAMP NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_user_model (user_id, name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- @@
ALTER TABLE users
  ADD COLUMN company_profile JSON NULL,
  ADD COLUMN is_profile_locked BOOLEAN DEFAULT FALSE;
-- @@
ALTER TABLE custom_finance_models
  ADD COLUMN org_type VARCHAR(50) DEFAULT 'member',
  ADD COLUMN client_company_profile JSON NULL,
  ADD COLUMN kg_0 JSON NULL,
  ADD COLUMN kg_temp_1 JSON NULL,
  ADD COLUMN kg_temp_2 JSON NULL,
  ADD COLUMN selected_base_template VARCHAR(50) NULL,
  ADD COLUMN review_comments JSON NULL;
