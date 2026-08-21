from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.agent import agent
from app.logging_config import configure_logging


class ChatRequest(BaseModel):
    message: str = Field(
        min_length=1,
        max_length=4000,
    )


class ChatResponse(BaseModel):
    answer: str
    message_count: int


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging()
    await agent.initialize()
    yield


app = FastAPI(
    title="MCP Tool Agent",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest) -> ChatResponse:
    try:
        result = await agent.run(request.message)
        return ChatResponse(**result)
    except Exception as exc:
        import logging

        logging.getLogger("api").exception("agent_request_failed")

        raise HTTPException(
            status_code=500,
            detail=str(exc),
        ) from exc