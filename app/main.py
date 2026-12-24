from contextlib import asynccontextmanager

from fastapi import FastAPI

from .db import Base, engine
from .routers import actions, admin, auth, chat, documents, ops


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)  # Week 4: replace with Alembic migrations
    yield


app = FastAPI(title="SecureDesk AI", version="0.3.0", lifespan=lifespan)
app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(documents.router)
app.include_router(chat.router)
app.include_router(ops.router)
app.include_router(actions.router)


@app.get("/health", tags=["meta"])
def health():
    return {"status": "ok"}
