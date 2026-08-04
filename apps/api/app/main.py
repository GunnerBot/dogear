"""FastAPI application entrypoint.

Dev run: ``uvicorn app.main:app --reload``
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.routers import chat, documents, sessions

app = FastAPI(title="dogear API", version="0.1.0")

# The browser frontend (dogear-web) is a separate origin, so it needs CORS to
# reach the API and read the SSE /chat stream.
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(documents.router)
app.include_router(sessions.router)
app.include_router(chat.router)


@app.get("/health", tags=["health"])
def health() -> dict[str, str]:
    return {"status": "ok"}
