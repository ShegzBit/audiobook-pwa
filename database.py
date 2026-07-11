import logging
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker, declarative_base

logger = logging.getLogger(__name__)

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./novel_reader.db")
TURSO_AUTH_TOKEN = os.environ.get("TURSO_AUTH_TOKEN")

_IS_TURSO = "libsql" in DATABASE_URL or (TURSO_AUTH_TOKEN and "sqlite" not in DATABASE_URL and "///" not in DATABASE_URL)

if _IS_TURSO:
    hostname = DATABASE_URL.replace("libsql://", "").split("?")[0].strip("/")
    connect_args = {"auth_token": TURSO_AUTH_TOKEN} if TURSO_AUTH_TOKEN else {}
    engine = create_engine(
        f"sqlite+libsql://{hostname}?secure=true",
        connect_args=connect_args,
        pool_pre_ping=True,
        pool_recycle=300,
    )
else:
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False},
    )
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def safe_close(db):
    """Close a DB session without raising on stale connections."""
    if db is None:
        return
    try:
        db.close()
    except Exception:
        logger.debug("Ignored error closing DB session (likely stale Hrana stream)")


def init_db():
    from models import Job, Chapter, Novel, Episode, Batch, BatchItem  # noqa: F401
    Base.metadata.create_all(bind=engine)

    migrations = [
        ("jobs", "progress_pct", "INTEGER"),
        ("jobs", "progress_msg", "VARCHAR(200)"),
        ("chapters", "synthesis_duration_seconds", "FLOAT"),
        ("chapters", "audio_duration_seconds", "FLOAT"),
    ]
    for table, col, col_type in migrations:
        try:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}"))
        except Exception:
            pass  # column already exists — fine


def get_db():
    db = SessionLocal()
    try:
        yield db
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        raise
    finally:
        safe_close(db)
