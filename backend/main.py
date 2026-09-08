"""HTTP API that uploads auditions to GCS and requests Gemini evaluations."""

import asyncio
import logging
import json
import os
import re
from uuid import uuid4
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from google.api_core.exceptions import PreconditionFailed
from google.cloud import storage
from google.adk.runners import Runner
from google.adk.sessions.in_memory_session_service import InMemorySessionService
from google.genai.types import Content, Part
from starlette.concurrency import run_in_threadpool

from backend.clickhouse_mcp import cached_video_urls
from my_agent.agent import root_agent

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UI_DIRECTORY = PROJECT_ROOT / "ui"
FILENAME_PATTERN = re.compile(r"^(?P<actor_name>.+)_(?P<actor_id>[^_]+)\.(?P<extension>mp4|mov|webm)$", re.IGNORECASE)
MAX_UPLOAD_SIZE_BYTES = 2 * 1024 * 1024 * 1024
SHORTLIST_LIMIT = 5
logger = logging.getLogger(__name__)


def configured_parallel_screenings() -> int:
    """Return a safe per-request bound for concurrent actor evaluations."""
    raw_value = os.getenv("MAX_CONCURRENT_SCREENINGS", "3")
    try:
        return min(max(int(raw_value), 1), 5)
    except ValueError:
        logger.warning("Invalid MAX_CONCURRENT_SCREENINGS=%r; using 3.", raw_value)
        return 3


MAX_CONCURRENT_SCREENINGS = configured_parallel_screenings()
AGENT_APP_NAME = "audition_automater"
agent_session_service = InMemorySessionService()
agent_runner = Runner(
    app_name=AGENT_APP_NAME,
    agent=root_agent,
    session_service=agent_session_service,
)

app = FastAPI(title="Audition Automater API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:8000").split(","),
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


def parse_actor_filename(filename: str) -> tuple[str, str]:
    """Extract actor metadata from `actorname_actor_id.ext` filenames."""
    match = FILENAME_PATTERN.match(Path(filename).name)
    if not match:
        raise HTTPException(
            status_code=422,
            detail=(
                f"'{filename}' must use actorname_actor_id.mp4 format "
                "(for example: aisha_patel_AP001.mp4)."
            ),
        )
    actor_name = match.group("actor_name").replace("_", " ").strip().title()
    return actor_name, match.group("actor_id")


def storage_safe_name(value: str) -> str:
    """Turn a user-provided name into a readable, safe GCS path segment."""
    safe_value = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    if not safe_value:
        raise HTTPException(status_code=422, detail="Audition name and ID must contain letters or numbers.")
    return safe_value


def audition_folder(audition_name: str, audition_id: str) -> str:
    """Return the dedicated virtual GCS folder for one audition."""
    return f"auditions/{storage_safe_name(audition_name)}--{storage_safe_name(audition_id)}"


def gcs_uri_for_object(object_name: str) -> str:
    """Return the canonical URI used as the video's cross-system identity."""
    bucket_name = os.getenv("GCS_BUCKET")
    if not bucket_name:
        raise HTTPException(status_code=500, detail="GCS_BUCKET is not configured on the server.")
    return f"gs://{bucket_name}/{object_name}"


def upload_to_gcs_if_missing(upload: UploadFile, object_name: str) -> tuple[str, bool]:
    """Upload a file once, using the deterministic object path as its identity."""
    bucket_name = os.getenv("GCS_BUCKET")
    if not bucket_name:
        raise HTTPException(status_code=500, detail="GCS_BUCKET is not configured on the server.")
    client = storage.Client()
    blob = client.bucket(bucket_name).blob(object_name)
    video_uri = gcs_uri_for_object(object_name)
    if blob.exists():
        return video_uri, False
    upload.file.seek(0)
    try:
        # The precondition also prevents duplicate objects if two requests race.
        blob.upload_from_file(
            upload.file,
            content_type=upload.content_type or "video/mp4",
            if_generation_match=0,
        )
    except PreconditionFailed:
        return video_uri, False
    return video_uri, True


def label_for_score(score: int) -> str:
    if score >= 90:
        return "Exceptional match"
    if score >= 80:
        return "Strong match"
    if score >= 70:
        return "Promising match"
    return "Needs review"


def to_candidate(result: dict) -> dict:
    score = int(result["overall_score"])
    return {
        "name": result["actor_name"],
        "actor_id": result["actor_id"],
        "score": score,
        "label": label_for_score(score),
        "evaluation": result["evaluation"],
        "metrics": [
            ["Emotion", result["emotional_score"]],
            ["Dialogue", result["dialogue_score"]],
            ["Expression", result["facial_expression_score"]],
            ["Body", result["body_language_score"]],
            ["Character", result["character_score"]],
        ],
        "video_url": result["video_url"],
    }


def database_row_to_evaluation(row: dict) -> dict:
    """Normalize ClickHouse's JSON row types for the UI response."""
    return {
        **row,
        **{field: int(row[field]) for field in (
            "overall_score", "emotional_score", "dialogue_score", "facial_expression_score", "body_language_score", "character_score"
        )},
    }


def shortlist_response(evaluations: list[dict]) -> dict:
    """Return all stored candidates plus the top ranked finalists for the UI."""
    candidates = [to_candidate(evaluation) for evaluation in evaluations]
    return {
        "candidates": candidates,
        "shortlist": candidates[:SHORTLIST_LIMIT],
        "count": len(candidates),
        "shortlist_count": min(len(candidates), SHORTLIST_LIMIT),
        "source": "clickhouse",
    }


async def call_root_agent_tool(tool_name: str, arguments: dict) -> dict:
    """Run one controlled ADK root-agent invocation and return its tool result."""
    user_id = "screening-api"
    session_id = str(uuid4())
    await agent_session_service.create_session(
        app_name=AGENT_APP_NAME,
        user_id=user_id,
        session_id=session_id,
    )
    prompt = (
        f"Execute the {tool_name} tool now. Use it exactly once and do not call any other tool. "
        f"Tool arguments: {json.dumps(arguments)}"
    )
    tool_result: dict | None = None
    async for event in agent_runner.run_async(
        user_id=user_id,
        session_id=session_id,
        new_message=Content(role="user", parts=[Part(text=prompt)]),
    ):
        for part in (getattr(event, "content", None) and event.content.parts) or []:
            function_response = getattr(part, "function_response", None)
            if (
                function_response
                and getattr(function_response, "name", None) == tool_name
                and isinstance(getattr(function_response, "response", None), dict)
            ):
                tool_result = function_response.response
    if tool_result is None:
        raise RuntimeError(f"The ADK root agent did not execute {tool_name}.")
    return tool_result


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/auditions/{audition_id}/rankings")
async def audition_rankings(audition_id: str, audition_name: str | None = None) -> dict:
    """Fetch the database-backed shortlist through the ADK root agent."""
    try:
        response = await call_root_agent_tool(
            "fetch_audition_shortlist", {"audition_id": audition_id}
        )
        raw_evaluations = response.get("evaluations")
        if not isinstance(raw_evaluations, list):
            raise RuntimeError("The root agent returned an invalid shortlist response.")
        evaluations = [database_row_to_evaluation(row) for row in raw_evaluations]
    except Exception as error:
        logger.exception("Unable to load ClickHouse rankings for audition %s", audition_id)
        raise HTTPException(status_code=503, detail=str(error)) from error

    return shortlist_response(evaluations)


@app.post("/api/screen")
async def screen_auditions(
    studio_name: Annotated[str, Form()],
    audition_name: Annotated[str, Form()],
    audition_id: Annotated[str, Form()],
    role_name: Annotated[str, Form()],
    casting_instructions: Annotated[str, Form()],
    videos: Annotated[list[UploadFile], File()],
    reference_video: Annotated[UploadFile | None, File()] = None,
) -> dict:
    if not videos:
        raise HTTPException(status_code=422, detail="Upload at least one audition video.")

    folder = audition_folder(audition_name, audition_id)
    validated_videos = []
    for video in videos:
        if not video.filename:
            raise HTTPException(status_code=422, detail="Every uploaded video needs a filename.")
        actor_name, actor_id = parse_actor_filename(video.filename)
        if video.size is not None and video.size > MAX_UPLOAD_SIZE_BYTES:
            raise HTTPException(status_code=413, detail=f"'{video.filename}' exceeds the 2GB upload limit.")
        validated_videos.append((video, actor_name, actor_id))

    # root_agent is the configured ADK capability boundary: it exposes both the
    # Gemini video-analysis capability and official ClickHouse MCP toolset. The
    # service uploads files, then delegates screening and persistence to it.
    if not root_agent:
        raise HTTPException(status_code=500, detail="Audition ADK agent is unavailable.")

    try:
        new_uploads = 0
        skipped_uploads = 0
        new_evaluations = 0
        skipped_evaluations = 0

        # Use the deterministic GCS URI as the cache key. One read-only MCP
        # query identifies completed evaluations before GCS or Gemini is used.
        unique_videos = []
        seen_video_uris = set()
        for video, actor_name, actor_id in validated_videos:
            object_name = f"{folder}/{Path(video.filename).name}"
            video_uri = gcs_uri_for_object(object_name)
            if video_uri in seen_video_uris:
                skipped_uploads += 1
                skipped_evaluations += 1
                continue
            seen_video_uris.add(video_uri)
            unique_videos.append((video, actor_name, actor_id, object_name, video_uri))

        completed_video_uris = await cached_video_urls(audition_id, seen_video_uris)
        pending_videos = []
        for video, actor_name, actor_id, object_name, video_uri in unique_videos:
            if video_uri in completed_video_uris:
                skipped_uploads += 1
                skipped_evaluations += 1
                continue
            pending_videos.append((video, actor_name, actor_id, object_name))

        reference_video_uri = None
        reference_performance_summary = None
        if pending_videos and reference_video and reference_video.filename:
            reference_suffix = Path(reference_video.filename).suffix.lower()
            if reference_suffix not in {".mp4", ".mov", ".webm"}:
                raise HTTPException(status_code=422, detail="Reference video must be MP4, MOV, or WebM.")
            reference_object_name = f"{folder}/reference/{Path(reference_video.filename).name}"
            reference_video_uri, _ = await run_in_threadpool(upload_to_gcs_if_missing, reference_video, reference_object_name)
            reference_response = await call_root_agent_tool(
                "summarize_reference_performance",
                {"reference_video_uri": reference_video_uri},
            )
            reference_performance_summary = reference_response.get("reference_performance_summary")
            if not isinstance(reference_performance_summary, str) or not reference_performance_summary.strip():
                raise RuntimeError("The root agent returned an invalid reference performance summary.")

        screening_semaphore = asyncio.Semaphore(MAX_CONCURRENT_SCREENINGS)

        async def screen_one_video(
            video: UploadFile, actor_name: str, actor_id: str, object_name: str
        ) -> tuple[bool, str]:
            """Upload and screen one actor tape within the per-request limit."""
            async with screening_semaphore:
                video_uri, uploaded = await run_in_threadpool(
                    upload_to_gcs_if_missing, video, object_name
                )
                response = await call_root_agent_tool(
                    "analyze_and_store_audition",
                    {
                        "actor_name": actor_name,
                        "actor_id": actor_id,
                        "audition_name": audition_name,
                        "audition_id": audition_id,
                        "studio_name": studio_name,
                        "role_name": role_name,
                        "video_uri": video_uri,
                        "casting_instructions": casting_instructions,
                        "reference_performance_summary": reference_performance_summary,
                    },
                )
                status = response.get("status")
                if status not in {"saved", "duplicate"}:
                    raise RuntimeError("The root agent returned an invalid screening response.")
                return uploaded, status

        outcomes = await asyncio.gather(
            *(screen_one_video(*pending_video) for pending_video in pending_videos)
        )
        for uploaded, status in outcomes:
            if uploaded:
                new_uploads += 1
            else:
                skipped_uploads += 1
            if status == "saved":
                new_evaluations += 1
            else:
                skipped_evaluations += 1

        shortlist = await call_root_agent_tool(
            "fetch_audition_shortlist", {"audition_id": audition_id}
        )
        raw_evaluations = shortlist.get("evaluations")
        if not isinstance(raw_evaluations, list):
            raise RuntimeError("The root agent returned an invalid shortlist response.")
        stored_evaluations = [database_row_to_evaluation(row) for row in raw_evaluations]
    except Exception as error:
        logger.exception("Audition screening failed for audition %s", audition_id)
        raise HTTPException(status_code=503, detail=str(error)) from error

    return {
        **shortlist_response(stored_evaluations),
        "created": {"gcs_uploads": new_uploads, "evaluations": new_evaluations},
        "skipped_duplicates": {"gcs_uploads": skipped_uploads, "evaluations": skipped_evaluations},
    }


app.mount("/assets", StaticFiles(directory=UI_DIRECTORY), name="assets")


@app.get("/")
def frontend() -> FileResponse:
    return FileResponse(UI_DIRECTORY / "index.html")
