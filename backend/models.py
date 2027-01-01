
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    Uuid,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class AppUser(Base):
    __tablename__ = "app_users"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'admin')", name="ck_app_users_role"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False, index=True
    )
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="user")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class MCPClient(Base):
    __tablename__ = "mcp_clients"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    api_key_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    title: Mapped[str] = mapped_column(
        String(200), nullable=False, default="New chat"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )
    owner_user_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("app_users.id", ondelete="SET NULL"),
        nullable=True, index=True
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    conversation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class Dataset(Base):
    __tablename__ = "datasets"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=True, index=True
    )
    owner_client_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("mcp_clients.id", ondelete="SET NULL"),
        nullable=True, index=True
    )
    organization_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="SET NULL"),
        nullable=True, index=True
    )
    owner_user_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("app_users.id", ondelete="SET NULL"),
        nullable=True, index=True
    )
    table_name: Mapped[str] = mapped_column(
        String(63), nullable=False, unique=True
    )
    original_filename: Mapped[str] = mapped_column(
        String(255), nullable=False
    )
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class DatasetAccess(Base):
    __tablename__ = "dataset_access"

    __table_args__ = (
        UniqueConstraint(
            "client_id", "dataset_id",
            name="uq_dataset_access_client_dataset"
        ),
        CheckConstraint(
            "can_write = FALSE OR can_read = TRUE",
            name="ck_dataset_access_write_requires_read",
        ),
        CheckConstraint(
            "can_approve = FALSE OR can_read = TRUE",
            name="ck_dataset_access_approve_requires_read",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    client_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("mcp_clients.id", ondelete="CASCADE"),
        nullable=False, index=True
    )
    dataset_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=False, index=True
    )
    can_read: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    can_write: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    can_approve: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class DatasetMutation(Base):
    __tablename__ = "dataset_mutations"

    __table_args__ = (
        CheckConstraint(
            "operation IN ('update', 'delete')",
            name="ck_dataset_mutation_operation",
        ),
        CheckConstraint(
            "status IN ('pending', 'completed', 'cancelled', 'expired')",
            name="ck_dataset_mutation_status",
        ),
        CheckConstraint(
            "approval_status IN "
            "('not_approved', 'pending', 'approved', 'rejected')",
            name="ck_dataset_mutation_approval_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    dataset_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=False, index=True
    )
    table_name: Mapped[str] = mapped_column(String(63), nullable=False)
    operation: Mapped[str] = mapped_column(String(10), nullable=False)
    conditions: Mapped[list[dict]] = mapped_column(JSONB, nullable=False)
    values: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    expected_rows: Mapped[int] = mapped_column(Integer, nullable=False)
    proposal_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", index=True
    )

    requester_client_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("mcp_clients.id", ondelete="SET NULL"),
        nullable=True, index=True
    )
    requester_user_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("app_users.id", ondelete="SET NULL"),
        nullable=True, index=True
    )
    approval_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="not_approved", index=True
    )
    approver_client_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("mcp_clients.id", ondelete="SET NULL"),
        nullable=True, index=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    rejected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    approval_reason: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    rows_affected: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )


class DatasetMutationApproval(Base):
    __tablename__ = "dataset_mutation_approvals"

    __table_args__ = (
        UniqueConstraint(
            "mutation_id",
            name="uq_dataset_mutation_final_decision",
        ),
        CheckConstraint(
            "decision IN ('approved', 'rejected')",
            name="ck_dataset_mutation_approval_decision",
        ),
        CheckConstraint(
            "requester_client_id <> approver_client_id",
            name="ck_dataset_mutation_different_approver",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    mutation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("dataset_mutations.id", ondelete="CASCADE"),
        nullable=False
    )
    requester_client_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("mcp_clients.id", ondelete="RESTRICT"),
        nullable=False
    )
    approver_client_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("mcp_clients.id", ondelete="RESTRICT"),
        nullable=False
    )
    decision: Mapped[str] = mapped_column(String(20), nullable=False)
    proposal_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class MCPAuditLog(Base):
    __tablename__ = "mcp_audit_logs"

    # The existing PostgreSQL column is BIGSERIAL.
    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    organization_id: Mapped[UUID | None] = mapped_column(
        Uuid, nullable=True, index=True
    )
    client_id: Mapped[UUID | None] = mapped_column(
        Uuid, nullable=True, index=True
    )
    actor_user_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("app_users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    dataset_id: Mapped[UUID | None] = mapped_column(
        Uuid, nullable=True, index=True
    )
    interface: Mapped[str] = mapped_column(String(20), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(100), nullable=False)
    operation: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    details: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )



from uuid import UUID, uuid4
from datetime import datetime

from sqlalchemy import (
    String,
    Text,
    Float,
    DateTime,
    ForeignKey,
    Integer,
)
from sqlalchemy.orm import Mapped, mapped_column
from pgvector.sqlalchemy import Vector


class UserMemory(Base):
    __tablename__ = "user_memories"

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid4
    )

    user_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )

    organization_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )

    memory_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        index=True
    )

    content: Mapped[str] = mapped_column(
        Text,
        nullable=False
    )

    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(1536),
        nullable=True
    )

    importance: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=0.5
    )

    source_conversation_id: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
        index=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now
    )




    from sqlalchemy import (
    String,
    Integer,
    Text,
    DateTime,
    ForeignKey,
    UniqueConstraint,
)

class MemoryProcessingJob(Base):
    __tablename__ = "memory_processing_jobs"

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid4
    )

    user_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )

    conversation_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True
    )

    start_message_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("messages.id", ondelete="CASCADE"),
        nullable=False
    )

    end_message_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("messages.id", ondelete="CASCADE"),
        nullable=False
    )

    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="pending",
        index=True
    )

    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0
    )

    last_error: Mapped[str | None] = mapped_column(
        Text,
        nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True
    )
    processed_message_count: Mapped[int] = mapped_column(
    Integer,
    nullable=False,
    default=0
)

    extraction_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1
    )

    __table_args__ = (
        UniqueConstraint(
            "conversation_id",
            "start_message_id",
            "end_message_id",
            name="uq_memory_job_message_batch"
        ),
    )



from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    ForeignKey,
    String,
    Text,
    Uuid,
)



class ConversationSummary(Base):

    __tablename__ = "conversation_summaries"

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid4,
    )

    user_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("app_users.id", ondelete="CASCADE"),
        nullable=False,
    )

    organization_id: Mapped[UUID] = mapped_column(
    Uuid,
    ForeignKey("organizations.id", ondelete="CASCADE"),
    nullable=False,
    index=True,
)

    source_conversation_id: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )

    title: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    summary: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    summary_type: Mapped[str] = mapped_column(
        String(50),
        default="conversation",
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

class MemorySummaryLink(Base):

    __tablename__ = "memory_summary_links"

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid4,
    )

    memory_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("user_memories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    summary_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("conversation_summaries.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    relevance: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=1.0,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )

    __table_args__ = (
        UniqueConstraint(
            "memory_id",
            "summary_id",
            name="uq_memory_summary",
        ),
        CheckConstraint(
            "relevance >= 0 AND relevance <= 1",
            name="chk_memory_summary_relevance",
        ),
    )