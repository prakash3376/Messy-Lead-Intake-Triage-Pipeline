from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from app import batch_tables, review_tables, webhook_tables  # noqa: F401 - Register application tables.
from app.config import Settings
from app.intake_tables import metadata

configured_url = Settings().database_url
if configured_url is None:
    raise RuntimeError("Set DATABASE_URL before running migrations.")
database_url = configured_url.get_secret_value()

if context.is_offline_mode():
    context.configure(url=database_url, target_metadata=metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(database_url, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
