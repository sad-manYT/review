"""Scope tags to projects and enforce case-insensitive uniqueness."""

import sqlalchemy as sa

from alembic import op

revision = "8a1b2c3d4e5f"
down_revision = "4962cd214505"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM users GROUP BY lower(email) HAVING count(*) > 1)
               OR EXISTS (SELECT 1 FROM users GROUP BY lower(username) HAVING count(*) > 1)
               OR EXISTS (
                   SELECT 1 FROM categories
                   GROUP BY project_id, lower(name) HAVING count(*) > 1
               ) THEN
                RAISE EXCEPTION
                    'Resolve case-insensitive user or category duplicates before upgrading';
            END IF;
        END
        $$;
        """
    )
    op.create_index("uq_users_email_ci", "users", [sa.text("lower(email)")], unique=True)
    op.create_index("uq_users_username_ci", "users", [sa.text("lower(username)")], unique=True)
    op.create_index(
        "uq_categories_project_name_ci",
        "categories",
        ["project_id", sa.text("lower(name)")],
        unique=True,
    )
    op.create_table(
        "auth_limits",
        sa.Column("key", sa.String(128), primary_key=True),
        sa.Column("window", sa.BigInteger(), primary_key=True),
        sa.Column("count", sa.Integer(), nullable=False),
    )
    op.add_column("tags", sa.Column("project_id", sa.Uuid(), nullable=True))
    op.drop_constraint("uq_tags_name", "tags", type_="unique")
    # Keep one original ID for each used tag. Unattached tags retain their original
    # ID and name with no project, which keeps them outside the project APIs.
    op.execute(
        """
        CREATE TEMP TABLE review_tag_mapping ON COMMIT DROP AS
        SELECT tag_id, project_id,
               CASE WHEN row_number() OVER (PARTITION BY tag_id ORDER BY project_id) = 1
                    THEN tag_id ELSE gen_random_uuid() END AS target_id
        FROM (
            SELECT DISTINCT tt.tag_id, t.project_id
            FROM task_tags tt JOIN tasks t ON t.id = tt.task_id
        ) links
        """
    )
    op.execute(
        """
        UPDATE tags SET project_id = m.project_id
        FROM review_tag_mapping m
        WHERE tags.id = m.tag_id AND m.target_id = m.tag_id
        """
    )
    op.execute(
        """
        INSERT INTO tags (id, name, project_id)
        SELECT m.target_id, tags.name, m.project_id
        FROM review_tag_mapping m JOIN tags ON tags.id = m.tag_id
        WHERE m.target_id <> m.tag_id
        """
    )
    op.execute(
        """
        UPDATE task_tags tt SET tag_id = m.target_id
        FROM tasks t JOIN review_tag_mapping m ON m.project_id = t.project_id
        WHERE tt.task_id = t.id AND tt.tag_id = m.tag_id AND m.target_id <> m.tag_id
        """
    )
    op.create_foreign_key(
        "fk_tags_project_id_projects",
        "tags",
        "projects",
        ["project_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_tags_project_id", "tags", ["project_id"])
    op.create_unique_constraint("uq_tags_project_id", "tags", ["project_id", "name"])


def downgrade() -> None:
    raise RuntimeError("Project tag scopes cannot be reverted without losing data")
