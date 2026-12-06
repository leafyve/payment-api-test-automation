import os

from sqlalchemy import create_engine


def engine_from_env():
    return create_engine(
        os.environ["PAYMENT_DATABASE_URL"],
        isolation_level="READ COMMITTED",
        pool_pre_ping=True,
    )
