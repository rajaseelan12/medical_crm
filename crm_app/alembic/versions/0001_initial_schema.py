"""Initial schema from SQLAlchemy models (replaces legacy db.php bootstrap).

Revision ID: 0001
Revises:
Create Date: 2026-05-05

"""

from typing import Sequence, Union

from alembic import op

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    from app.database import Base
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=bind)


def downgrade() -> None:
    bind = op.get_bind()
    from app.database import Base

    Base.metadata.drop_all(bind=bind)
