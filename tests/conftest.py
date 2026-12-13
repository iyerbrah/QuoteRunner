"""
Every test gets an empty database.

By default it's a fresh SQLite file. With TEST_DATABASE_URL set (CI's Postgres
job does this), every test runs against that Postgres instead, emptied first,
so the whole suite proves the app works on both.
"""

import os

import pytest
from sqlmodel import SQLModel

from app import config, db

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")


@pytest.fixture(autouse=True)
def empty_database(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(db, "_engine", None)
    if TEST_DATABASE_URL:
        engine = db.make_engine(TEST_DATABASE_URL)
        SQLModel.metadata.drop_all(engine)
        engine.dispose()
    yield
    if db._engine is not None:
        db._engine.dispose()
