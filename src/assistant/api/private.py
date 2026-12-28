"""Loopback-only site process without chat workers or Telegram credentials."""

from fastapi import FastAPI

from assistant.services.sites import router

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy"}
