from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.session import SessionManager

app = FastAPI(title="Night Watch", version="1.0.0")
_manager = SessionManager()


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    raw_body = await request.body()
    status, body = await _manager.handle_raw_body(raw_body)
    return JSONResponse(status_code=status, content=body)
