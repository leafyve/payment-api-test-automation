import os
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text


@pytest.fixture
def engine():
    url = os.environ.get("PAYMENT_TEST_DATABASE_URL")
    if not url:
        pytest.fail(
            "Set PAYMENT_TEST_DATABASE_URL to a disposable PostgreSQL database."
        )

    schema = f"payment_test_{uuid4().hex}"
    admin = create_engine(url)
    if admin.dialect.name != "postgresql":
        admin.dispose()
        pytest.fail("The integration suite requires PostgreSQL.")
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))

    isolated = create_engine(
        url,
        connect_args={"options": f"-csearch_path={schema} -clock_timeout=20000"},
        isolation_level="READ COMMITTED",
    )
    try:
        with isolated.begin() as conn:
            config = Config("alembic.ini")
            config.attributes["connection"] = conn
            command.upgrade(config, "head")
        yield isolated
    finally:
        isolated.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


@pytest.fixture
def app_factory(engine):
    def build():
        from payment_api.api import create_app

        return create_app(engine)

    return build


@pytest.fixture
def app(app_factory):
    return app_factory()


@pytest.fixture
def client(app):
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client
