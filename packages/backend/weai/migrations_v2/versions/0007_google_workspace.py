"""Single-use Workspace OAuth attempts and one verified credential binding per user."""

import sqlalchemy as sa
from alembic import op

revision = '0007_google_workspace'
down_revision = '0006_ar_model_tiers'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'ar_google_workspace_connection',
        sa.Column('user_id', sa.String(), sa.ForeignKey('ar_ow_user.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('connection_id', sa.String(36), unique=True, nullable=False),
        sa.Column('session_id', sa.Text(), sa.ForeignKey('ar_ow_oauth_session.id', ondelete='SET NULL'), unique=True),
        sa.Column('generation', sa.BigInteger(), nullable=False),
        sa.Column('state', sa.String(32), nullable=False),
        sa.Column('subject', sa.Text()),
        sa.Column('account_email', sa.Text()),
        sa.Column('scopes', sa.JSON(), nullable=False),
    )
    op.create_table(
        'ar_google_workspace_attempt',
        sa.Column('state_hash', sa.String(64), primary_key=True),
        sa.Column('user_id', sa.String(), sa.ForeignKey('ar_ow_user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('expires_at', sa.BigInteger(), nullable=False),
        sa.Column('browser_hash', sa.String(64), nullable=False),
        sa.Column('session_hash', sa.String(64), nullable=False),
        sa.Column('generation', sa.BigInteger(), nullable=False),
        sa.Column('context', sa.Text(), nullable=False),
    )
    for column in ('user_id', 'expires_at'):
        op.create_index(f'ix_ar_google_workspace_attempt_{column}', 'ar_google_workspace_attempt', [column])


def downgrade():
    op.drop_table('ar_google_workspace_attempt')
    op.drop_table('ar_google_workspace_connection')
