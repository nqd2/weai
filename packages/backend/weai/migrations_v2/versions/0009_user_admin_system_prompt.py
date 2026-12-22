"""Add nullable admin-only system prompt column to ar_ow_user."""

import sqlalchemy as sa
from alembic import op

revision = '0009_user_admin_system_prompt'
down_revision = '0008_workspace_documents'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('ar_ow_user', sa.Column('admin_system_prompt', sa.Text(), nullable=True))


def downgrade():
    op.drop_column('ar_ow_user', 'admin_system_prompt')
