"""Database engine/session factory. SQLite is the local/test runtime; PostgreSQL + PostGIS is the production target."""
from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


def make_engine(database_url: str):
    connect_args = {}
    if database_url.startswith("sqlite"):
        connect_args = {"check_same_thread": False}
        if ":memory:" in database_url:
            from sqlalchemy.pool import StaticPool

            return create_engine(database_url, connect_args=connect_args, poolclass=StaticPool, future=True)
    return create_engine(database_url, connect_args=connect_args, pool_pre_ping=True, future=True)


def make_sessionmaker(engine):
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
