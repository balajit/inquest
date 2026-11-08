"""Catalog models. Fixture input for mapping extraction."""

from sqlalchemy import Column, Integer, String
from sqlalchemy.orm import declarative_base, mapped_column

Base = declarative_base()


class Order(Base):
    """One customer order."""

    __tablename__ = "orders"

    order_id = Column("order_id", Integer, primary_key=True)
    status = mapped_column(String(32))


class Ledger(Base):
    """Append-only postings without a declared table."""

    id = Column(Integer, primary_key=True)
