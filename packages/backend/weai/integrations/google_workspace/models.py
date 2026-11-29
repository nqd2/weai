from sqlalchemy import JSON, BigInteger, Column, ForeignKey, String, Text

from weai.internal.db import Base


class WorkspaceConnection(Base):
    __tablename__ = 'ar_google_workspace_connection'

    user_id = Column(String, ForeignKey('ar_ow_user.id', ondelete='CASCADE'), primary_key=True)
    connection_id = Column(String(36), unique=True, nullable=False)
    session_id = Column(Text, ForeignKey('ar_ow_oauth_session.id', ondelete='SET NULL'), unique=True)
    generation = Column(BigInteger, nullable=False)
    state = Column(String(32), nullable=False)
    subject = Column(Text)
    account_email = Column(Text)
    scopes = Column(JSON, nullable=False)


class WorkspaceAttempt(Base):
    __tablename__ = 'ar_google_workspace_attempt'

    state_hash = Column(String(64), primary_key=True)
    user_id = Column(String, ForeignKey('ar_ow_user.id', ondelete='CASCADE'), index=True, nullable=False)
    expires_at = Column(BigInteger, nullable=False, index=True)
    browser_hash = Column(String(64), nullable=False)
    session_hash = Column(String(64), nullable=False)
    generation = Column(BigInteger, nullable=False)
    context = Column(Text, nullable=False)
