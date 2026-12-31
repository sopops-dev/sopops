"""Index the columns per-rule counts read, so Insights doesn't read every rule result.

Migrations run in one transaction, so this blocks writes to `rule_results` while it builds. On a large Postgres database,
build it before upgrading, and this finds it there:

    CREATE INDEX CONCURRENTLY ix_rule_results_wording ON rule_results
        (workspace_id, procedure_id, rule_id, kind, index, rule_text_hash, option, option_of) INCLUDE (session_id, status, id);

If that build fails it leaves an invalid index behind: drop it and build again before upgrading."""
from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = depends_on = None

NAME = "ix_rule_results_wording"


def upgrade():
    op.create_index(NAME, "rule_results", ["workspace_id", "procedure_id", "rule_id", "kind", "index", "rule_text_hash", "option", "option_of"],
                    postgresql_include=["session_id", "status", "id"], if_not_exists=True)


def downgrade():
    op.drop_index(NAME, table_name="rule_results")
