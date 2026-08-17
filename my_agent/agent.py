from functools import cached_property

from google.adk.agents import LlmAgent
from google.adk.models import Gemini
from google.genai import Client
from google.genai.types import Part
import json
from google.adk.tools.mcp_tool.mcp_toolset import MCPToolset
from google.adk.tools.mcp_tool.mcp_session_manager import StdioConnectionParams
from mcp import StdioServerParameters
import os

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
    reference_video_uri: str | None = None,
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
        "\nA director-supplied reference performance is attached. Use it only to understand the intended scene tone, pacing, emotional arc, and performance choices. Judge the actor independently; do not reward imitation or compare personal traits.\n"
        if reference_video_uri else ""
    )

    prompt = f"""
You are an expert AI casting assistant.

Analyze the actor's audition video according to the director's
instructions below.

DIRECTOR'S INSTRUCTIONS:
{casting_instructions}
{reference_context}

Evaluate ONLY the actor's performance.

Evaluate the following criteria:

1. Emotional authenticity
2. Dialogue delivery
3. Facial expression
4. Body language
5. Character interpretation

For each criterion:
- Give a score from 0 to 100.
- Explain the reason for the score.
- Provide specific evidence from the video.
- Mention timestamps when possible.

Also provide:
- Overall score from 0 to 100
- Strengths
- Areas for improvement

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

Assign a numerical score from 0 to 100 for each criterion.
The score must be an integer.
evaluation should contain six concise sentences explaining the overall score and each of the five performance criteria. one sentence per criterion, in this order: overall performance, emotional authenticity, dialogue delivery, facial expression, body language, character interpretation. Each sentence should be based on evidence from the video and should not exceed 30 words.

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

    # Use the same global Vertex AI endpoint
    client = Client(
        vertexai=True,
        location="global",
    )

    video_parts = [Part.from_uri(file_uri=video_uri, mime_type="video/mp4")]
    if reference_video_uri:
        video_parts.append(Part.from_uri(file_uri=reference_video_uri, mime_type="video/mp4"))

    response = client.models.generate_content(
        model="gemini-3.5-flash",
        contents=[
            *video_parts,
            prompt,
        ],
    )

    result = (response.text or "").strip()

    # Remove markdown fences if Gemini returns ```json ... ```
    if result.startswith("```"):
        result = result.replace("```json", "").replace("```", "").strip()

    return json.loads(result)

clickhouse_mcp = None
if all(os.getenv(name) for name in ("CLICKHOUSE_HOST", "CLICKHOUSE_PORT", "CLICKHOUSE_USER", "CLICKHOUSE_PASSWORD")):
  clickhouse_mcp = MCPToolset(
      connection_params=StdioConnectionParams(
          server_params=StdioServerParameters(
              command="uv",
              args=["run", "--with", "mcp-clickhouse", "--python", "3.13", "mcp-clickhouse"],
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
  model=GlobalGemini(model='gemini-3.5-flash'),
  description=(
      'AI casting assistant that evaluates actor audition performances according to a director\'s instructions and produces structured performance scores and evidence.'
  ),
  sub_agents=[],
  instruction='You are Audition Casting Agent, an AI assistant for film and video casting. Use the video-analysis tool to evaluate only the actor performance against the supplied role and director instructions. Score emotional authenticity, dialogue delivery, facial expression, body language, and character interpretation from 0 to 100. Do not evaluate protected characteristics or physical attractiveness. Base every observation on the video. Return a concise six-sentence evaluation: overall, emotional authenticity, dialogue delivery, facial expression, body language, and character interpretation. When ClickHouse MCP is available, use it to persist completed evaluations to audition_scoring_data and query an audition shortlist ranked by overall score.',tools=[tool for tool in [analyze_audition_video, clickhouse_mcp] if tool],
  )
