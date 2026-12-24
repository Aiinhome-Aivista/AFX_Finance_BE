"""Admin Panel endpoints. Every function is auth_required + admin_required: the role is checked on the server for each call."""
from flask import current_app, g, jsonify, request

from app.db import get_db
from app.security import admin_required, auth_required
from app.services.admin_service import AdminService
from ._helpers import json_body


def _svc():
    return AdminService(get_db(), g.user_id, current_app.config.get("APP_CONFIG"), request.remote_addr)


def _guard(fn):
    return auth_required(admin_required(fn))


@_guard
def overview():
    s = _svc()
    return jsonify({"schema_ready": s.schema_ready(), **s.dashboard()})


@_guard
def users_list():
    return jsonify(_svc().list_users(request.args))


@_guard
def user_create():
    return jsonify(_svc().create_user(json_body())), 201


@_guard
def user_get(uid):
    return jsonify(_svc().user_detail(uid))


@_guard
def user_update(uid):
    return jsonify(_svc().update_user(uid, json_body()))


@_guard
def user_delete_preview(uid):
    return jsonify(_svc().delete_preview(uid))


@_guard
def user_delete(uid):
    return jsonify(_svc().delete_user(uid, json_body()))


@_guard
def companies_list():
    return jsonify(_svc().list_companies(request.args))


@_guard
def workspaces_list():
    return jsonify(_svc().list_workspaces(request.args))


@_guard
def workspace_get(wid):
    return jsonify(_svc().workspace_detail(wid))


@_guard
def workspace_update(wid):
    return jsonify(_svc().update_workspace(wid, json_body()))


@_guard
def workspace_delete(wid):
    return jsonify(_svc().delete_workspace(wid, json_body(), permanent=False))


@_guard
def workspace_purge(wid):
    return jsonify(_svc().delete_workspace(wid, json_body(), permanent=True))


@_guard
def published_list():
    return jsonify(_svc().list_workspaces(request.args, published_only=True))


@_guard
def published_get(wid):
    return jsonify(_svc().published_model(wid))


@_guard
def assignments_list():
    return jsonify(_svc().list_assignments(request.args))


@_guard
def assignments_create():
    return jsonify(_svc().create_assignments(json_body())), 201


@_guard
def assignment_revoke(aid):
    return jsonify(_svc().revoke_assignment(aid))


@_guard
def audit_list():
    return jsonify(_svc().audit_logs(request.args))


@_guard
def llm_list():
    return jsonify(_svc().list_llm())


@_guard
def llm_create():
    return jsonify(_svc().create_llm(json_body(), current_app._get_current_object())), 201


@_guard
def llm_update(item_id):
    return jsonify(_svc().update_llm(item_id, json_body(), current_app._get_current_object()))


@_guard
def llm_delete(item_id):
    return jsonify(_svc().delete_llm(item_id, current_app._get_current_object()))


@_guard
def llm_activate(item_id):
    return jsonify(_svc().activate_llm(item_id, current_app._get_current_object()))


@_guard
def llm_toggle(item_id):
    return jsonify(_svc().toggle_llm(item_id, json_body(), current_app._get_current_object()))


@_guard
def llm_deactivate():
    return jsonify(_svc().deactivate_llm(current_app._get_current_object()))


@_guard
def llm_test():
    return jsonify(_svc().test_llm(json_body()))


@_guard
def settings_get():
    return jsonify(_svc().get_settings())


@_guard
def settings_update():
    return jsonify(_svc().update_settings(json_body()))
