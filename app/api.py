import logging
import uuid
from contextlib import asynccontextmanager
from typing import Literal

import groq
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from app.agent import ComplianceAssistant
from app.audit import recent_entries, record_tool_calls
from app.logging_config import configure_logging
from itops import seed
from itops.db import database_path
from itops.policy import ROLE_DESCRIPTIONS, ROLE_TOOLS

logger = logging.getLogger("api")

Role = Literal["viewer", "it_ops", "compliance_officer", "auditor"]


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str = Field(default_factory=lambda: uuid.uuid4().hex, max_length=64)


class ToolCall(BaseModel):
    tool: str
    arguments: dict
    success: bool
    result_count: int | None = None
    error: str | None = None


class ChatResponse(BaseModel):
    answer: str
    role: Role
    session_id: str
    tools_used: list[ToolCall]


assistant = ComplianceAssistant()


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging()
    if not database_path().exists():
        seed.main()
    yield


app = FastAPI(
    title="IT Operations & Compliance Assistant",
    description=(
        "Ask questions about IT assets, ISO 27001 findings and Jira delivery KPIs. "
        "The assistant only uses the tools your role allows, and every tool call is audit-logged. "
        "In this demo the role comes from the X-Role header; in production it would come from SSO."
    ),
    version="2.0.0",
    lifespan=lifespan,
)


def current_role(x_role: Role = Header("viewer")) -> Role:
    return x_role


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/roles")
async def roles() -> dict:
    return {role: {"description": ROLE_DESCRIPTIONS[role], "tools": sorted(tools)} for role, tools in ROLE_TOOLS.items()}


@app.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest, role: Role = Depends(current_role)) -> ChatResponse:
    try:
        result = await assistant.run(request.message, role, request.session_id)
    except groq.AuthenticationError:
        raise HTTPException(status_code=502, detail="The LLM provider rejected the API key. Check GROQ_API_KEY.")
    except groq.RateLimitError:
        raise HTTPException(status_code=429, detail="LLM rate limit reached. Try again in a minute.")
    except groq.GroqError as exc:
        if "api_key" in str(exc).lower():
            raise HTTPException(status_code=503, detail="GROQ_API_KEY is not set on the server.")
        logger.exception("llm_request_failed")
        raise HTTPException(status_code=502, detail="The LLM request failed. See server logs.")
    except Exception:
        # Details go to the server log, not to the client
        logger.exception("agent_request_failed")
        raise HTTPException(status_code=500, detail="The assistant failed to answer. See server logs.")

    record_tool_calls(request.session_id, role, request.message, result["tools_used"])
    return ChatResponse(answer=result["answer"], role=role, session_id=request.session_id, tools_used=result["tools_used"])


@app.get("/audit")
async def audit(limit: int = 100, role: Role = Depends(current_role)) -> list[dict]:
    if role != "auditor":
        raise HTTPException(status_code=403, detail="Only the auditor role can read the audit log.")
    return recent_entries(min(max(limit, 1), 1000))
