import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import models  # noqa: F401  (registers ORM tables)
from .database import Base, engine
from .routers.realtime import router as realtime_router
from .routers.transcriptions import router as transcriptions_router
from .stt import load_model


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    await asyncio.to_thread(load_model)
    yield


app = FastAPI(title="Speech to Text", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(transcriptions_router)
app.include_router(realtime_router)


@app.get("/health")
def health():
    return {"status": "ok"}
