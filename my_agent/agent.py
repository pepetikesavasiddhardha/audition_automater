from functools import cached_property

from google.adk.agents import LlmAgent
from google.adk.models import Gemini
from google.genai import Client
from google.genai.types import GenerateContentConfig, Part
import json
from google.adk.tools.mcp_tool.mcp_toolset import MCPToolset
from google.adk.tools.mcp_tool.mcp_session_manager import StdioConnectionParams
from mcp import StdioServerParameters
from backend.clickhouse_mcp import (
    clickhouse_session,
    ensure_schema,
    evaluation_exists,
    ranked_evaluations,
    save_evaluation,
)
import asyncio
import os


MODEL_NAME = "gemini-3.5-flash"

class GlobalGemini(Gemini):
  """Pins the Vertex AI client to the `global` location.

  gemini-3 series models are only served from `global`; the default ADK
  `Gemini` integration constructs a `google.genai.Client` whose location
  defaults to the AgentEngine instance's region (e.g. `us-central1`) and
  fails with model-not-found for these models. Subclassing per the override
  pattern documented on `google.adk.models.google_llm.Gemini` lets the agent
  keep running in its regional AgentEngine instance while routing the model
  request to the global endpoint.
  """

  @cached_property
  def api_client(self) -> Client:
    return Client(vertexai=True, location="global")

def analyze_audition_video(
    actor_name: str,
    actor_id: str,
    audition_name: str,
    audition_id: str,
    studio_name: str,
    role_name: str,
    video_uri: str,
    casting_instructions: str,
    reference_performance_summary: str | None = None,
) -> dict:
    """
    Analyze an actor's audition video using Gemini.

    Args:
        video_uri: Google Cloud Storage URI of the video.
                   Example: gs://my-bucket/actor_001.mp4

        casting_instructions: Director's requirements for the audition.

    Returns:
        Structured evaluation of the actor's performance.
    """

    reference_context = (
        "\nDIRECTOR REFERENCE PERFORMANCE SUMMARY:\n"
        f"{reference_performance_summary}\n"
        "Use this only as direction for the intended scene tone, pacing, emotional arc, and performance choices. "
        "Judge the actor independently; do not reward imitation or compare personal traits.\n"
        if reference_performance_summary else ""
    )

    prompt = f"""
You are an expert AI casting assistant.

Analyze the actor's audition video according to the director's
instructions below.

DIRECTOR'S INSTRUCTIONS:
{casting_instructions}
{reference_context}

Evaluate ONLY the actor's performance.

Return integer scores from 0 to 100 for these criteria:

1. Emotional authenticity
2. Dialogue delivery
3. Facial expression
4. Body language
5. Character interpretation

Do NOT judge:
- Race
- Ethnicity
- Gender
- Physical attractiveness
- Personal characteristics unrelated to performance.

The audition metadata is:

Actor name: {actor_name}
Actor ID: {actor_id}
Audition name: {audition_name}
Audition ID: {audition_id}
Studio name: {studio_name}
Role name: {role_name}
Video URL: {video_uri}

The overall score and every criterion score must be integers.
The evaluation must be no more than 80 words. Use six short, evidence-based clauses in this order: overall performance, emotional authenticity, dialogue delivery, facial expression, body language, character interpretation. Do not include timestamps, strengths, areas for improvement, markdown, or any keys not shown below.

Return ONLY valid JSON in this format:

{{
    "actor_name": "{actor_name}",
    "actor_id": "{actor_id}",
    "audition_name": "{audition_name}",
    "audition_id": "{audition_id}",
    "studio_name": "{studio_name}",
    "role_name": "{role_name}",
    "video_url": "{video_uri}",

    "overall_score": 0,
    "emotional_score": 0,
    "dialogue_score": 0,
    "facial_expression_score": 0,
    "body_language_score": 0,
    "character_score": 0,

    "evaluation": ""
}}
"""

    video_parts = [Part.from_uri(file_uri=video_uri, mime_type="video/mp4")]

    client = Client(vertexai=True, location="global")
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=[
            *video_parts,
            prompt,
        ],
        config=GenerateContentConfig(response_mime_type="application/json"),
    )

    result = (response.text or "").strip()

    # Remove markdown fences if Gemini returns ```json ... ```
    if result.startswith("```"):
        result = result.replace("```json", "").replace("```", "").strip()

    return json.loads(result)


def summarize_reference_performance(reference_video_uri: str) -> dict:
    """Summarize a director reference tape once for reuse across candidates.

    The summary describes only the intended performance direction. It is not an
    evaluation of the reference performer and must not be used for identity or
    appearance comparisons.
    """
    prompt = """
You are assisting a casting director. Analyze this director-supplied reference
performance and return a concise reusable performance-direction summary for
evaluating self-tape auditions.

Describe only:
- scene tone and emotional arc;
- pacing, energy, and dialogue-delivery style;
- body-language and facial-expression choices;
- character interpretation and any notable acting beats.

Do not identify or evaluate the person in the video. Do not mention physical
appearance, protected characteristics, or a score. Return plain text in at
most 140 words.
"""
    client = Client(vertexai=True, location="global")
    response = client.models.generate_content(
        model=MODEL_NAME,
        contents=[
            Part.from_uri(file_uri=reference_video_uri, mime_type="video/mp4"),
            prompt,
        ],
    )
    summary = (response.text or "").strip()
    if not summary:
        raise ValueError("Gemini did not return a reference performance summary.")
    return {"reference_performance_summary": summary}


async def analyze_and_store_audition(
    actor_name: str,
    actor_id: str,
    audition_name: str,
    audition_id: str,
    studio_name: str,
    role_name: str,
    video_uri: str,
    casting_instructions: str,
    reference_performance_summary: str | None = None,
) -> dict:
    """Evaluate one uploaded self-tape with Gemini and persist it through ClickHouse MCP.

    This is the controlled root-agent tool used by the screening API. It keeps
    duplicate detection, Gemini analysis, and ClickHouse persistence within the
    ADK agent invocation rather than in the FastAPI route.
    """
    async with clickhouse_session() as session:
        await ensure_schema(session)
        if await evaluation_exists(session, audition_id, actor_id, video_uri):
            return {
                "status": "duplicate",
                "actor_id": actor_id,
                "video_url": video_uri,
            }

    evaluation = await asyncio.to_thread(
        analyze_audition_video,
        actor_name,
        actor_id,
        audition_name,
        audition_id,
        studio_name,
        role_name,
        video_uri,
        casting_instructions,
        reference_performance_summary,
    )

    async with clickhouse_session() as session:
        await ensure_schema(session)
        saved = await save_evaluation(session, evaluation)
    return {
        "status": "saved" if saved else "duplicate",
        "evaluation": evaluation,
    }


async def fetch_audition_shortlist(audition_id: str) -> dict:
    """Fetch the persistent, score-descending shortlist through ClickHouse MCP."""
    async with clickhouse_session() as session:
        await ensure_schema(session)
        evaluations = await ranked_evaluations(session, audition_id)
    return {"evaluations": evaluations}

clickhouse_mcp = None
if all(os.getenv(name) for name in ("CLICKHOUSE_HOST", "CLICKHOUSE_PORT", "CLICKHOUSE_USER", "CLICKHOUSE_PASSWORD")):
  clickhouse_mcp = MCPToolset(
      connection_params=StdioConnectionParams(
          server_params=StdioServerParameters(
            command="mcp-clickhouse",
            args=[],
              env={
                  "CLICKHOUSE_HOST": os.environ["CLICKHOUSE_HOST"], "CLICKHOUSE_PORT": os.environ["CLICKHOUSE_PORT"],
                  "CLICKHOUSE_USER": os.environ["CLICKHOUSE_USER"], "CLICKHOUSE_PASSWORD": os.environ["CLICKHOUSE_PASSWORD"],
                  "CLICKHOUSE_SECURE": "true", "CLICKHOUSE_ALLOW_WRITE_ACCESS": "true",
              },
          ), timeout=60,
      ),
  )

root_agent = LlmAgent(
  name='Audition_Casting_Agent',
  model=GlobalGemini(model=MODEL_NAME),
  description=(
      'AI casting assistant that evaluates actor audition performances according to a director\'s instructions and produces structured performance scores and evidence.'
  ),
  sub_agents=[],
  instruction='You are Audition Casting Agent, an AI assistant for film and video casting. For a request to summarize a director reference tape, you MUST call summarize_reference_performance exactly once. For a request to screen an uploaded self-tape, you MUST call analyze_and_store_audition exactly once using the supplied metadata, video URI, director instructions, and optional reference performance summary. For a request to retrieve a shortlist, you MUST call fetch_audition_shortlist exactly once using the audition ID. Do not score protected characteristics or physical attractiveness. Do not perform database work in prose: use the provided tools. Return a short confirmation after the required tool call completes.',tools=[tool for tool in [summarize_reference_performance, analyze_and_store_audition, fetch_audition_shortlist, analyze_audition_video, clickhouse_mcp] if tool],
  )
