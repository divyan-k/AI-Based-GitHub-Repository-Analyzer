"""Create core analysis tables.

Revision ID: 20260422_0001
Revises:
Create Date: 2026-04-22 00:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "20260422_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute('CREATE EXTENSION IF NOT EXISTS "pgcrypto";')

    op.create_table(
        "repositories",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False, server_default=sa.text("gen_random_uuid()")),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("owner", sa.Text(), nullable=False),
        sa.Column("repo_name", sa.Text(), nullable=False),
        sa.Column("default_branch", sa.Text(), nullable=True),
        sa.Column("size_kb", sa.Integer(), nullable=True),
        sa.Column("file_count", sa.Integer(), nullable=True),
        sa.Column("total_loc", sa.Integer(), nullable=True),
        sa.Column("languages", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("dep_graph", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("last_analyzed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("url", name="uq_repositories_url"),
    )
    op.create_index("ix_repositories_owner_repo_name", "repositories", ["owner", "repo_name"], unique=False)

    op.create_table(
        "analysis_jobs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("repository_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="PENDING"),
        sa.Column("is_async", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("celery_task_id", sa.Text(), nullable=True),
        sa.Column("progress_pct", sa.SmallInteger(), nullable=True, server_default="0"),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["repository_id"], ["repositories.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_analysis_jobs_repository_id", "analysis_jobs", ["repository_id"], unique=False)
    op.create_index("ix_analysis_jobs_status", "analysis_jobs", ["status"], unique=False)

    op.create_table(
        "results",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("repository_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("repo_score", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("security_score", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("doc_score", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("complexity_score", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("composite_score", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("file_scores", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("findings", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("static_findings", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("llm_findings", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("security_findings", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("file_summaries", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("repo_summary", sa.Text(), nullable=True),
        sa.Column("exec_summary", sa.Text(), nullable=True),
        sa.Column("markdown_report", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["job_id"], ["analysis_jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["repository_id"], ["repositories.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_results_job_id", "results", ["job_id"], unique=False)
    op.create_index("ix_results_repository_id", "results", ["repository_id"], unique=False)

    op.create_table(
        "viva_questions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("repository_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("question_text", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("difficulty", sa.SmallInteger(), nullable=False),
        sa.Column("target_file", sa.Text(), nullable=True),
        sa.Column("target_lines", postgresql.ARRAY(sa.Integer()), nullable=True),
        sa.Column("rationale", sa.Text(), nullable=True),
        sa.Column("model_answer_hint", sa.Text(), nullable=True),
        sa.Column("is_approved", sa.Boolean(), nullable=True),
        sa.Column("teacher_note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["job_id"], ["analysis_jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["repository_id"], ["repositories.id"], ondelete="CASCADE"),
        sa.CheckConstraint("difficulty BETWEEN 1 AND 3", name="ck_viva_questions_difficulty_1_3"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_viva_questions_job_id", "viva_questions", ["job_id"], unique=False)
    op.create_index("ix_viva_questions_type", "viva_questions", ["type"], unique=False)

    op.execute(
        """
        CREATE OR REPLACE FUNCTION set_updated_at()
        RETURNS TRIGGER AS $$
        BEGIN
          NEW.updated_at = NOW();
          RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    for table_name in ("repositories", "analysis_jobs"):
        op.execute(
            f"""
            CREATE TRIGGER trigger_{table_name}_updated_at
            BEFORE UPDATE ON {table_name}
            FOR EACH ROW
            EXECUTE FUNCTION set_updated_at();
            """
        )


def downgrade() -> None:
    for table_name in ("viva_questions", "results", "analysis_jobs", "repositories"):
        op.execute(f"DROP TRIGGER IF EXISTS trigger_{table_name}_updated_at ON {table_name};")
    op.execute("DROP FUNCTION IF EXISTS set_updated_at;")

    op.drop_index("ix_viva_questions_type", table_name="viva_questions")
    op.drop_index("ix_viva_questions_job_id", table_name="viva_questions")
    op.drop_table("viva_questions")

    op.drop_index("ix_results_job_id", table_name="results")
    op.drop_index("ix_results_repository_id", table_name="results")
    op.drop_table("results")

    op.drop_index("ix_analysis_jobs_status", table_name="analysis_jobs")
    op.drop_index("ix_analysis_jobs_repository_id", table_name="analysis_jobs")
    op.drop_table("analysis_jobs")

    op.drop_index("ix_repositories_owner_repo_name", table_name="repositories")
    op.drop_table("repositories")
