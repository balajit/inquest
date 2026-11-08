"""Engine wiring. Fixture input for mapping extraction."""

from sqlalchemy import create_engine

engine = create_engine("postgresql://storedb_ro@db:5432/storedb")
