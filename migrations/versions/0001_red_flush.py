"""red flush workflow"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_red_flush"
down_revision = None
branch_labels = None
depends_on = None

def upgrade():
    op.create_table("invoices",
        sa.Column("id", sa.Uuid(), primary_key=True), sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False), sa.Column("installment_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_status", sa.Enum("issued", "not_invoiced", "red_flushed", name="invoicestatus"), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True)))
    op.create_table("installment_states", sa.Column("installment_id", sa.Uuid(), primary_key=True),
                    sa.Column("invoice_status", sa.String(40), nullable=False))
    op.create_table("red_flush_requests",
        sa.Column("id", sa.Uuid(), primary_key=True), sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), sa.ForeignKey("invoices.id"), nullable=False),
        sa.Column("reason", sa.String(40), nullable=False), sa.Column("explanation", sa.Text()),
        sa.Column("status", sa.Enum("pending_finance", "pending_owner", "completed", name="flushstatus"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True)))
    op.create_table("audit_logs", sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False), sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("actor", sa.String(200), nullable=False), sa.Column("action", sa.String(80), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False), sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()))
    op.create_table("reissue_links", sa.Column("new_invoice_id", sa.Uuid(),
                    sa.ForeignKey("invoices.id"), primary_key=True),
                    sa.Column("reissue_of", sa.Uuid(), sa.ForeignKey("invoices.id"), nullable=False))

def downgrade():
    op.drop_table("reissue_links")
    op.drop_table("audit_logs")
    op.drop_table("red_flush_requests")
    op.drop_table("installment_states")
    op.drop_table("invoices")
    op.execute("DROP TYPE IF EXISTS flushstatus")
    op.execute("DROP TYPE IF EXISTS invoicestatus")
