import os
from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

load_dotenv(override=True)

DATABASE_URL = os.getenv("DATABASE_URL")
<<<<<<< HEAD
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is not set")

=======
>>>>>>> fcf29003c71ad4ebd3d3bd21c0561a1f720c1c92
# Neon/Heroku-style URLs start with postgres:// or postgresql://.
# Pin them to the psycopg2 driver we installed.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg2://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://", 1)

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
<<<<<<< HEAD
        db.close()
=======
        db.close()
>>>>>>> fcf29003c71ad4ebd3d3bd21c0561a1f720c1c92
