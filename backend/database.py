import os

from dotenv import load_dotenv
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

load_dotenv()

database_url = os.getenv("DATABASE_URL")
if not database_url:
    raise RuntimeError("DATABASE_URL must be set before starting the backend.")

# The async engine needs an async-capable driver. Plain and psycopg2 URLs are
# switched to psycopg 3, so the existing DATABASE_URL keeps working.
url = make_url(database_url)
if url.drivername in {"postgresql", "postgresql+psycopg2"}:
    url = url.set(drivername="postgresql+psycopg")

engine = create_async_engine(url, pool_pre_ping=True)

sessionmaker = async_sessionmaker(
    bind=engine,
    autoflush=False,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    pass


async def get_db():
    db = sessionmaker()
    try:
        yield db
    finally:
        await db.close()
