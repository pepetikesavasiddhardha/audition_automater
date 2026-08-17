"""Runtime persistence through the official mcp-clickhouse server."""

import json
import os
from contextlib import asynccontextmanager
from typing import Any

from mcp import ClientSession, StdioServerParameters, stdio_client


def clickhouse_is_configured() -> bool:
    return all(os.getenv(name) for name in ("CLICKHOUSE_HOST", "CLICKHOUSE_PORT", "CLICKHOUSE_USER", "CLICKHOUSE_PASSWORD"))


@asynccontextmanager
async def clickhouse_session():
    """Start the official ClickHouse MCP server for one backend operation."""
    if not clickhouse_is_configured():
        raise RuntimeError("ClickHouse is not configured. Set CLICKHOUSE_HOST, CLICKHOUSE_PORT, CLICKHOUSE_USER, and CLICKHOUSE_PASSWORD.")
    params = StdioServerParameters(
        command="uv",
        args=["run", "--with", "mcp-clickhouse", "--python", "3.13", "mcp-clickhouse"],
        env={
            **os.environ,
            "CLICKHOUSE_HOST": os.environ["CLICKHOUSE_HOST"],
            "CLICKHOUSE_PORT": os.environ["CLICKHOUSE_PORT"],
            "CLICKHOUSE_USER": os.environ["CLICKHOUSE_USER"],
            "CLICKHOUSE_PASSWORD": os.environ["CLICKHOUSE_PASSWORD"],
            "CLICKHOUSE_SECURE": os.getenv("CLICKHOUSE_SECURE", "true"),
            "CLICKHOUSE_ALLOW_WRITE_ACCESS": "true",
        },
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            yield session


async def execute_query(session: ClientSession, query: str) -> list[dict[str, Any]]:
    """Call the official MCP query tool and normalize JSON result rows."""
    available_tools = (await session.list_tools()).tools
    query_tool = next((tool for tool in available_tools if tool.name in {"run_query", "execute_query", "query"}), None)
    if not query_tool:
        tool_names = ", ".join(tool.name for tool in available_tools)
        raise RuntimeError(f"The ClickHouse MCP server exposes no query tool. Available tools: {tool_names}")
    properties = query_tool.inputSchema.get("properties", {})
    argument_name = "query" if "query" in properties else "sql" if "sql" in properties else next(iter(properties), "query")
    response = await session.call_tool(query_tool.name, {argument_name: query})
    if response.isError:
        message = " ".join(getattr(item, "text", "") for item in response.content)
        raise RuntimeError(f"ClickHouse MCP query failed: {message}")

    rows: list[dict[str, Any]] = []
    for item in response.content:
        text = getattr(item, "text", "")
        if not text:
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, list):
            rows.extend(row for row in payload if isinstance(row, dict))
        elif isinstance(payload, dict):
            for key in ("data", "rows", "result"):
                if isinstance(payload.get(key), list):
                    rows.extend(row for row in payload[key] if isinstance(row, dict))
                    break
    return rows


def quote(value: Any) -> str:
    """Quote a SQL literal for generated server-side statements."""
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


async def ensure_schema(session: ClientSession) -> None:
    await execute_query(session, """
        CREATE TABLE IF NOT EXISTS audition_scoring_data (
          actor_name String, actor_id String, audition_name String, audition_id String,
          studio_name String, role_name String, video_url String,
          overall_score UInt8, emotional_score UInt8, dialogue_score UInt8,
          facial_expression_score UInt8, body_language_score UInt8, character_score UInt8,
          evaluation String, created_at DateTime DEFAULT now()
        ) ENGINE = MergeTree
        ORDER BY (audition_id, overall_score, actor_id)
    """)


async def evaluation_exists(session: ClientSession, audition_id: str, actor_id: str, video_url: str) -> bool:
    """Return whether this exact audition video was already evaluated."""
    rows = await execute_query(session, f"""
        SELECT 1 AS exists
        FROM audition_scoring_data
        WHERE audition_id = {quote(audition_id)}
          AND actor_id = {quote(actor_id)}
          AND video_url = {quote(video_url)}
        LIMIT 1
    """)
    return bool(rows)


async def save_evaluation(session: ClientSession, evaluation: dict[str, Any]) -> bool:
    """Insert a new evaluation only when its audition video is not already stored."""
    if await evaluation_exists(session, evaluation["audition_id"], evaluation["actor_id"], evaluation["video_url"]):
        return False
    columns = [
        "actor_name", "actor_id", "audition_name", "audition_id", "studio_name", "role_name", "video_url",
        "overall_score", "emotional_score", "dialogue_score", "facial_expression_score",
        "body_language_score", "character_score", "evaluation",
    ]
    values = ", ".join(quote(evaluation[column]) for column in columns)
    await execute_query(session, f"INSERT INTO audition_scoring_data ({', '.join(columns)}) VALUES ({values})")
    return True


async def ranked_evaluations(session: ClientSession, audition_id: str) -> list[dict[str, Any]]:
    # argMax gives one latest evaluation per actor when videos are uploaded in separate batches.
    return await execute_query(session, f"""
        SELECT
          actor_name, actor_id,
          argMax(audition_name, created_at) AS audition_name,
          argMax(studio_name, created_at) AS studio_name,
          argMax(role_name, created_at) AS role_name,
          argMax(video_url, created_at) AS video_url,
          argMax(overall_score, created_at) AS overall_score,
          argMax(emotional_score, created_at) AS emotional_score,
          argMax(dialogue_score, created_at) AS dialogue_score,
          argMax(facial_expression_score, created_at) AS facial_expression_score,
          argMax(body_language_score, created_at) AS body_language_score,
          argMax(character_score, created_at) AS character_score,
          argMax(evaluation, created_at) AS evaluation
        FROM audition_scoring_data
        WHERE audition_id = {quote(audition_id)}
        GROUP BY actor_name, actor_id
        ORDER BY overall_score DESC, actor_name ASC
    """)
