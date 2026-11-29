"""Freeze actor credentials and remote preconditions in document approvals/jobs."""
import sqlalchemy as sa
from alembic import op

revision = '0008_workspace_documents'
down_revision = '0007_google_workspace'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('ar_preview', sa.Column('workspace_binding', sa.Text(), nullable=True))
    op.add_column('ar_sync_job', sa.Column('workspace_binding', sa.Text(), nullable=True))
    op.add_column('ar_sync_job', sa.Column('write_started_at', sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE ar_sync_job SET status='blocked', error='Reconnect and create a new actor-bound preview' WHERE status != 'synced'")
    op.drop_table('ar_drive_credential')


def downgrade():
    op.create_table('ar_drive_credential', sa.Column('user_id', sa.String(), primary_key=True),
                    sa.Column('encrypted_refresh_token', sa.LargeBinary(), nullable=False),
                    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False))
    op.drop_column('ar_sync_job', 'write_started_at')
    op.drop_column('ar_sync_job', 'workspace_binding')
    op.drop_column('ar_preview', 'workspace_binding')
