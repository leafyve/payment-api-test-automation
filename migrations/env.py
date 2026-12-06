import os

from alembic import context
from sqlalchemy import create_engine, pool

from payment_api.models import Base


def migrate(connection):
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(
        url=os.environ["PAYMENT_DATABASE_URL"],
        target_metadata=Base.metadata,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    connection = context.config.attributes.get("connection")
    if connection is not None:
        migrate(connection)
    else:
        engine = create_engine(
            os.environ["PAYMENT_DATABASE_URL"], poolclass=pool.NullPool
        )
        try:
            with engine.connect() as connection:
                migrate(connection)
        finally:
            engine.dispose()
