# Admin Panel: assessment, plan and permission matrix

## 1. Existing architecture (what the code and migrations show)

* **Users / roles**: `users.role` is `ENUM('data_architect','data_analyst')` (migration 002). No `admin` role, no account status (active / deactivated),
  no soft delete. `users.last_login_at` exists. `AuthService.register` only accepts the two roles; `security.auth_required` reads the role from the
  DB on every request (token role is a fallback); `security.role_required(*roles)` guards routes; no admin guard exists.
* **Workspaces**: a workspace is a row of `custom_finance_models` (unique per `user_id`+`name`; `status SAVED|PUBLISHED`, `published_at`, `kg_0`,
  `kg_temp_1`, `kg_temp_2`, `selected_base_template`, `org_type`, `client_company_profile`, `workflow_id`) plus one `workflows` row per sub-domain
  (F1..F8) per user, all sharing the workspace name. The company is not a table: it is `users.company_profile` (members) or
  `custom_finance_models.client_company_profile` (consultants). Graph versions are in `user_graph_versions/nodes/edges`; files in `uploaded_files`.
  No archive / delete markers; `DELETE /api/workspace/custom-models/<name>` hard-deletes (creator only).
* **Foreign keys to users are `ON DELETE CASCADE`** (workflows, versions, files, proposals, conversations, ...): deleting a user row today would
  silently delete their workspaces. The Admin delete flow must therefore transfer or preserve before any removal.
* **Publishing / analyst access**: published = `custom_finance_models.status='PUBLISHED'` OR `published_at` set OR finalized workflow
  (`workflow_is_published`, `AnalystDashboardService.resolve_model`). Analysts may open ANY published model; there is no assignment concept.
  Architects may open any published workspace read-only (`shared_workspace.apply`).
* **Audit**: `audit_logs(id,user_id,action,entity_type,entity_id,detail,ip,created_at)` + `AuditRepository.log` + `controller._helpers.audit`.
  Written for analyst reads and a few others; no actor role, outcome, login events or admin actions; mutable.
* **ArangoDB**: read-only KG 0 reference and `telemetry_<slug>` collections (docs carry `workflow_id`). Nothing else per workspace.
* **Frontend**: `ProtectedRoute allowedRoles`, role-aware redirects in `App.jsx`, axios `http` client, Tailwind tokens, lucide-react.

## 2. Permission matrix

| Capability | Admin | Data Architect | Data Analyst |
|---|---|---|---|
| Admin APIs / pages (`/api/admin/*`) | yes | 403 | 403 |
| Manage users, roles, status, delete | yes (not self-demote / self-delete / last admin) | no | no |
| View all companies / workspaces | yes | own + published (read-only), unchanged | no |
| Transfer ownership, reassign architects, archive / restore / delete | yes | no | no |
| Unpublish / archive published model | yes | no (unchanged) | no |
| Assign / revoke models to analysts | yes | no | no |
| Inspect a published model (read-only) | yes | existing | assigned models only (when enforced) |
| Build / review / finalize / publish graphs | no (cannot edit ontology) | yes | no |
| Audit logs | read | no | no |

Enforcement: a new `admin_required` decorator on every admin route (server-side, role re-read from the DB), plus the analyst assignment check in
`resolve_model` and the published-model listing. Roles cannot be edited to `admin` by anyone except an existing admin; registration never
accepts `admin`.

## 3. Database plan (scripts written, NOT executed): `migrations/admin_panel/`

One combined, commented script: `migrations/admin_panel/admin_panel_schema.sql` (sections: users role/status, workspace lifecycle columns,
`workspace_architects`, `model_assignments`, `admin_settings`, audit columns, first-admin statement, optional append-only triggers, verify and
rollback statements). It is NOT run by the app or by `migrate.py`; the administrator applies it manually. ArangoDB: no schema change.

## Implemented API (all `/api/admin/*`, admin role enforced server-side)
overview, users (list/get/PATCH role+status/delete-preview/DELETE), companies, workspaces (list/get/PATCH archive|restore|unpublish|transfer_owner|set_architects,
DELETE soft, DELETE `/permanent`), published-models (list/get), assignments (list/POST/DELETE revoke), audit-logs, settings (GET/PATCH).
Workspaces are identified by `custom_finance_models.id` (not `workflow_id` as in the spec): one workspace spans several workflow rows.
Existing listing/access code hides archived/deleted/unpublished workspaces and honours the assignment switch only once the schema exists
(`app/lifecycle.py`); until then behaviour is unchanged.

## 4. Backend plan

New: `controller/admin_controller.py`, `app/services/admin_service.py` (+ `admin_users`, `admin_workspaces`, `admin_assignments`), `app/repositories/admin.py`.
Routes (none exist yet, no conflicts): the 16 proposed under `/api/admin/*`, plus `PATCH/POST` for archive / restore / transfer / unpublish,
`GET/PATCH /api/admin/settings`. Existing code touched minimally: `security.py` (admin guard; deactivated / deleted accounts rejected at login and
in `auth_required`), `auth_service.py` (login audit, status check, `last_login`), `domain_controller.list_custom_models` and
`analyst_dashboard_service.resolve_model` (hide archived / deleted workspaces; honour assignments when `analyst_assignment_enforced`),
`controller/_helpers.audit` (actor role, status). User deletion: confirm dialog data -> choose transfer to an architect or keep under the admin ->
transactional ownership transfer across the user_id tables -> mark `status='deleted'` (the row and the audit trail stay). Workspace delete:
soft by default; permanent delete is a separate endpoint with typed confirmation, removes the workspace's dependent MySQL rows in one
transaction and its Arango `telemetry_*` documents by `workflow_id`.

## 5. Frontend plan

`/admin/*` routes behind `ProtectedRoute allowedRoles={['admin']}`, an `AdminLayout` with the 8 sections, reusing existing cards / tables / dialogs
and styling; admins land on `/admin`. Architect and analyst screens unchanged. Loading / empty / error states and pagination on every table.

## 6. Tests

Backend pytest: admin authorization (architect / analyst 403), users, deletion with workspace preservation, ownership transfer, archive /
restore / delete, published listing, assignment + revoke + duplicate prevention + immediate revoke, cross-user isolation, audit records.
Frontend Vitest for each page and the API client, then `vite build`. Anything needing the new schema runs only after the scripts are applied.

## 7. Implementation phases

1. (done) assessment + scripts. 2. Backend foundation: admin guard, audit extension, user status / login checks. 3. Users + dashboard. 4. Companies /
workspaces / published models. 5. Assignments + enforcement switch. 6. Audit viewer + settings. 7. Frontend per section. 8. Tests and build.

## 8. Known limitations / decisions to confirm

* Enforcement is OFF by default (migration 009) so current analysts keep access until the administrator assigns models and turns it on.
* "Company" is derived from workspace profiles (no companies table); one company entry per distinct company name.
* Architect restriction to authorised workspaces is also behind a default-OFF switch because today every architect can open published workspaces.
* Browser verification will only be claimed if actually performed.
