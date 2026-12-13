"""Alembic environment. The connection is passed in by reels_bot.db.repo.migrate()."""

from __future__ import annotations

from alembic import context

from reels_bot.db.models import Base

target_metadata = Base.metadata
connection = context.config.attributes.get("connection")
if connection is None:  # pragma: no cover - only via the alembic CLI
    raise RuntimeError("Run migrations through reels_bot.db.repo.migrate()")

context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
with context.begin_transaction():
    context.run_migrations()
