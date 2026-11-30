"""Persist versioned session and procedure grades and step requirements."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0049"
down_revision = "0048"
branch_labels = depends_on = None


def upgrade():
    for table in ("sessions", "procedure_checks"):
        op.add_column(table, sa.Column("grade", sa.JSON().with_variant(JSONB(), "postgresql")))
    op.add_column("procedure_checks", sa.Column("missing_rules", sa.JSON().with_variant(JSONB(), "postgresql")))
    op.add_column("rule_results", sa.Column("grade_breach", sa.Boolean()))
    op.add_column("rule_results", sa.Column("required", sa.Boolean()))


def downgrade():
    for table, name in (("procedure_checks", "missing_rules"), ("rule_results", "grade_breach"), ("rule_results", "required"), ("procedure_checks", "grade"), ("sessions", "grade")):
        with op.batch_alter_table(table) as batch:
            batch.drop_column(name)
