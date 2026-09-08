"""Runtime persistence through the official mcp-clickhouse server."""

import json
import os
from contextlib import asynccontextmanager
from typing import Any

from mcp import ClientSession, StdioServerParameters, stdio_client


_schema_initialized = False


def clickhouse_is_configured() -> bool:
    return all(os.getenv(name) for name in ("CLICKHOUSE_HOST", "CLICKHOUSE_PORT", "CLICKHOUSE_USER", "CLICKHOUSE_PASSWORD"))


@asynccontextmanager
async def clickhouse_session():
    """Start the official ClickHouse MCP server for one backend operation."""
    if not clickhouse_is_configured():
        raise RuntimeError("ClickHouse is not configured. Set CLICKHOUSE_HOST, CLICKHOUSE_PORT, CLICKHOUSE_USER, and CLICKHOUSE_PASSWORD.")
    params = StdioServerParameters(
        command="mcp-clickhouse",
        args=[],
        env={
            **os.environ,
            "CLICKHOUSE_HOST": os.environ["CLICKHOUSE_HOST"],
            "CLICKHOUSE_PORT": os.environ["CLICKHOUSE_PORT"],
            "CLICKHOUSE_USER": os.environ["CLICKHOUSE_USER"],
            "CLICKHOUSE_PASSWORD": os.environ["CLICKHOUSE_PASSWORD"],
            "CLICKHOUSE_SECURE": os.getenv("CLICKHOUSE_SECURE", "true"),
            "CLICKHOUSE_ALLOW_WRITE_ACCESS": "true",
            "CLICKHOUSE_ALLOW_DROP": os.getenv("CLICKHOUSE_ALLOW_DROP", "false"),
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
        rows.extend(normalize_query_rows(payload))
    return rows


def normalize_query_rows(payload: Any) -> list[dict[str, Any]]:
    """Read named and positional row formats returned by ClickHouse MCP."""
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        return []

    columns = payload.get("columns")
    raw_rows = payload.get("rows")
    if isinstance(columns, list) and isinstance(raw_rows, list):
        return [
            dict(zip(columns, row))
            for row in raw_rows
            if isinstance(row, list) and len(row) == len(columns)
        ]
    for key in ("data", "rows", "result"):
        values = payload.get(key)
        if isinstance(values, list):
            return [row for row in values if isinstance(row, dict)]
    return []


def quote(value: Any) -> str:
    """Quote a SQL literal for generated server-side statements."""
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


async def ensure_schema(session: ClientSession) -> None:
    global _schema_initialized
    # Used only for a controlled, one-time recreation of disposable test data.
    # This flag is never set in the normal application configuration.
    recreate_test_table = os.getenv("CLICKHOUSE_RECREATE_TEST_TABLE", "").lower() == "true"
    if _schema_initialized and not recreate_test_table:
        return
    if recreate_test_table:
        await execute_query(session, "DROP TABLE IF EXISTS audition_scoring_data")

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
    # Existing hackathon tables may have been created before timestamps were
    # introduced for cross-batch rankings. Keep that table compatible.
    await execute_query(session, """
        ALTER TABLE audition_scoring_data
        ADD COLUMN IF NOT EXISTS created_at DateTime DEFAULT now()
    """)
    _schema_initialized = True


async def evaluation_exists(session: ClientSession, audition_id: str, video_url: str) -> bool:
    """Return whether this deterministic audition video URI was evaluated."""
    rows = await execute_query(session, f"""
        SELECT 1 AS exists
        FROM audition_scoring_data
        WHERE audition_id = {quote(audition_id)}
          AND video_url = {quote(video_url)}
        LIMIT 1
    """)
    return bool(rows)


async def cached_video_urls(audition_id: str, video_urls: set[str]) -> set[str]:
    """Return completed deterministic video URIs with one read-only MCP query."""
    if not video_urls:
        return set()
    values = ", ".join(quote(video_url) for video_url in video_urls)
    async with clickhouse_session() as session:
        await ensure_schema(session)
        rows = await execute_query(session, f"""
            SELECT video_url
            FROM audition_scoring_data
            WHERE audition_id = {quote(audition_id)}
              AND video_url IN ({values})
        """)
    return {str(row["video_url"]) for row in rows}


async def save_evaluation(session: ClientSession, evaluation: dict[str, Any]) -> bool:
    """Insert a new evaluation only when its audition video is not already stored."""
    if await evaluation_exists(session, evaluation["audition_id"], evaluation["video_url"]):
        return False
    columns = [
        "actor_name", "actor_id", "audition_name", "audition_id", "studio_name", "role_name", "video_url",
        "overall_score", "emotional_score", "dialogue_score", "facial_expression_score",
        "body_language_score", "character_score", "evaluation",
    ]
    values = ", ".join(quote(evaluation[column]) for column in columns)
    await execute_query(session, f"INSERT INTO audition_scoring_data ({', '.join(columns)}) VALUES ({values})")
    return True


async def ranked_evaluations(
    session: ClientSession, audition_id: str, audition_name: str | None = None
) -> list[dict[str, Any]]:
    """Return one latest result per actor, highest overall score first.

    Audition ID is the stable, user-controlled identity. Earlier Gemini output
    generated the stored display name, so using it as an exact database filter
    can incorrectly hide already-saved candidates.
    """
    # argMax gives one latest evaluation per actor when videos are uploaded in separate batches.
    return await execute_query(session, f"""
        SELECT
          actor_name, actor_id, latest_audition_name AS audition_name, studio_name, role_name, video_url,
          latest_overall_score AS overall_score,
          emotional_score, dialogue_score, facial_expression_score,
          body_language_score, character_score, evaluation
        FROM (
          SELECT
            actor_name, actor_id,
            argMax(scoring.audition_name, scoring.created_at) AS latest_audition_name,
            argMax(scoring.studio_name, scoring.created_at) AS studio_name,
            argMax(scoring.role_name, scoring.created_at) AS role_name,
            argMax(scoring.video_url, scoring.created_at) AS video_url,
            argMax(scoring.overall_score, scoring.created_at) AS latest_overall_score,
            argMax(scoring.emotional_score, scoring.created_at) AS emotional_score,
            argMax(scoring.dialogue_score, scoring.created_at) AS dialogue_score,
            argMax(scoring.facial_expression_score, scoring.created_at) AS facial_expression_score,
            argMax(scoring.body_language_score, scoring.created_at) AS body_language_score,
            argMax(scoring.character_score, scoring.created_at) AS character_score,
            argMax(scoring.evaluation, scoring.created_at) AS evaluation
          FROM audition_scoring_data AS scoring
          WHERE scoring.audition_id = {quote(audition_id)}
          GROUP BY actor_name, actor_id
        )
        ORDER BY latest_overall_score DESC, actor_name ASC
    """)
