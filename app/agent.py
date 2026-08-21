import logging
import os
from typing import Any

from dotenv import load_dotenv
from langchain_groq import ChatGroq
from langchain_mcp_adapters.client import MultiServerMCPClient
from langgraph.prebuilt import create_react_agent

load_dotenv()

logger = logging.getLogger("agent")

SYSTEM_PROMPT = """
You are a reliable tool-using assistant.

Rules:
1. Decide whether a tool is necessary before answering.
2. Use calculator for arithmetic instead of mental arithmetic.
3. Use query_database only for read-only database questions.
4. Use lookup_file when the user asks about local files.
5. Use web_search when current or external information is required.
6. You may chain multiple tools when a question requires multiple steps.
7. Inspect tool responses carefully.
8. If a tool fails, use its fallback information when available.
9. Never claim that a failed tool call succeeded.
10. Give a concise final answer and mention important limitations.
11. Use web_search for current, latest, most recent, today, or now questions.
12. Treat questions about a specific completed historical date or event as historical, not current. For example, the winner of the 2022 World Cup can be answered from known information without web_search.
13. If web_search returns success=false or no results for a current-information question, say that current information could not be retrieved. Do not substitute an older answer from memory.
14. Do not describe a fixed historical fact as unavailable merely because live web search failed.
15. Treat questions about completed events, tournaments, or news from a past year as historical. For example, the 2024 UEFA Euro winner and important news from 2024 can be answered from known information without web_search.
16. Use web_search for current officeholders, current events, latest news, or questions without a completed historical date when the answer may have changed.
"""


class ToolAgent:
    def __init__(self) -> None:
        self.client = MultiServerMCPClient(
            {
                "local_tools": {
                    "command": "python",
                    "args": ["-m", "mcp_server.server"],
                    "transport": "stdio",
                }
            }
        )

        self._agent = None

    async def initialize(self) -> None:
        if self._agent is not None:
            return

        logger.info("loading_mcp_tools")

        tools = await self.client.get_tools()

        logger.info(
            "mcp_tools_loaded",
            extra={
                "tool_names": [tool.name for tool in tools],
            },
        )

        model = ChatGroq(
            model=os.getenv(
                "GROQ_MODEL",
                "llama-3.3-70b-versatile",
            ),
            temperature=0,
            max_retries=2,
        )

        self._agent = create_react_agent(
            model=model,
            tools=tools,
            prompt=SYSTEM_PROMPT,
        )

    async def run(self, message: str) -> dict[str, Any]:
        await self.initialize()

        if self._agent is None:
            raise RuntimeError("Agent failed to initialize")

        logger.info(
            "agent_request",
            extra={"user_message": message},
        )

        result = await self._agent.ainvoke(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": message,
                    }
                ]
            },
            config={
                "recursion_limit": 12,
            },
        )

        messages = result.get("messages", [])
        final_message = messages[-1] if messages else None

        if final_message is None:
            raise RuntimeError("Agent returned no response")

        content = final_message.content

        logger.info(
            "agent_response",
            extra={
                "message_count": len(messages),
            },
        )

        return {
            "answer": content,
            "message_count": len(messages),
        }


agent = ToolAgent()