"""Company-profile / knowledge-graph columns of a user's workspace.

A "workspace" is a row of `custom_finance_models` (the table the app actually reads and writes).
"""
from ..db import Session, jdump, jload

ORG_TYPES = ("member", "consultant")
JSON_FIELDS = ("client_company_profile", "kg_0", "kg_temp_1", "kg_temp_2", "review_comments")
TEXT_FIELDS = ("org_type", "selected_base_template")


class WorkspaceRepository:
    def __init__(self, db: Session):
        self.db = db

    def details(self, user_id, workspace_id):
        """The new columns of one workspace, JSON decoded; None if it is not this user's workspace."""
        row = self.db.one(
            f"SELECT id, workflow_id, name, {', '.join(TEXT_FIELDS + JSON_FIELDS)} "
            "FROM custom_finance_models WHERE id=%s AND user_id=%s",
            (workspace_id, user_id),
        )
        if row:
            for f in JSON_FIELDS:
                row[f] = jload(row.get(f))
        return row

    def by_name(self, user_id, name):
        """The user's workspace with this name (underscores and spaces are interchangeable)."""
        spaced = name.replace("_", " ")
        row = self.db.one(
            f"SELECT id, workflow_id, name, {', '.join(TEXT_FIELDS + JSON_FIELDS)} "
            "FROM custom_finance_models WHERE user_id=%s AND name IN (%s,%s,%s) LIMIT 1",
            (user_id, name, spaced, spaced.replace(" ", "_")),
        )
        if row:
            for f in JSON_FIELDS:
                row[f] = jload(row.get(f))
        return row

    def update_details(self, user_id, workspace_id, **fields):
        """Partial update of the new columns. Column names are whitelisted; values are parameterised."""
        unknown = set(fields) - set(TEXT_FIELDS + JSON_FIELDS)
        if unknown:
            raise ValueError(f"Unknown workspace fields: {sorted(unknown)}")
        if "org_type" in fields and fields["org_type"] not in ORG_TYPES:
            raise ValueError(f"org_type must be one of {ORG_TYPES}")
        if not fields:
            return 0
        values = [jdump(v) if k in JSON_FIELDS and v is not None else v for k, v in fields.items()]
        assignments = ", ".join(f"{k}=%s" for k in fields)
        return self.db.execute(
            f"UPDATE custom_finance_models SET {assignments} WHERE id=%s AND user_id=%s",
            (*values, workspace_id, user_id),
        )
