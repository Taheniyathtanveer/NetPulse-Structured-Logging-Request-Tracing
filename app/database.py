from threading import Lock

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session


class Base(DeclarativeBase):
    pass


engine = create_engine("sqlite:///./netpulse.db", connect_args={"check_same_thread": False})
_schema_lock = Lock()
_schema_ready = False


def get_session():
    global _schema_ready
    if not _schema_ready:
        with _schema_lock:
            if not _schema_ready:
                Base.metadata.create_all(engine)
                _schema_ready = True
    with Session(engine) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise