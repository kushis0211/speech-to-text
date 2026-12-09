from fastapi import FastAPI
from .database import Base, engine
from . import models  # noqa: F401  (registers the table)

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Speech to Text")


@app.get("/health")
def health():
    return {"status": "ok"}