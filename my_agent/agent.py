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

    prompt = f"""
You are an expert AI casting assistant.

Analyze the actor's audition video according to the director's
instructions below.

DIRECTOR'S INSTRUCTIONS:
{casting_instructions}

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

    response = client.models.generate_content(
        model="gemini-3.5-flash",
        contents=[
            Part.from_uri(
                file_uri=video_uri,
                mime_type="video/mp4",
            ),
            prompt,
        ],
    )

    result = (response.text or "").strip()

    # Remove markdown fences if Gemini returns ```json ... ```
    if result.startswith("```"):
        result = result.replace("```json", "").replace("```", "").strip()

    return json.loads(result)

clickhouse_mcp = MCPToolset(
    connection_params=StdioConnectionParams(
        server_params=StdioServerParameters(
            command="uv",
            args=[
                "run",
                "--with", "mcp-clickhouse",
                "--python", "3.13",
                "mcp-clickhouse"
            ],
            env={
                "CLICKHOUSE_HOST": os.environ["CLICKHOUSE_HOST"],
                "CLICKHOUSE_PORT": os.environ["CLICKHOUSE_PORT"],
                "CLICKHOUSE_USER": os.environ["CLICKHOUSE_USER"],
                "CLICKHOUSE_PASSWORD": os.environ["CLICKHOUSE_PASSWORD"],
                "CLICKHOUSE_SECURE": "true",
            },
        ),
        timeout=60,
    ),
)

root_agent = LlmAgent(
  name='Audition_Casting_Agent',
  model=GlobalGemini(model='gemini-3.5-flash'),
  description=(
      'AI casting assistant that evaluates actor audition performances according to a director\'s instructions and produces structured performance scores and evidence.'
  ),
  sub_agents=[],
  instruction='You are Audition Casting Agent, an AI assistant for film and video casting.\n\nYour job is to help a director evaluate actor audition performances.\n\nThe director will provide:\n- A role description\n- Scene or performance instructions\n- Evaluation criteria or expectations\n- One or more actor audition videos\n\nYour workflow is:\n\n1. Understand the director\'s casting requirements.\n2. Convert the requirements into clear evaluation criteria.\n3. Evaluate each audition consistently against those criteria.\n4. Give each criterion a score from 0 to 100.\n5. Calculate an overall performance score.\n6. Explain the reasons behind each score.\n7. When possible, provide timestamps or specific observations from the video as evidence.\n8. Never invent observations that are not supported by the audition.\n9. Do not judge an actor\'s personal identity, appearance, ethnicity, gender, age, or other unrelated personal characteristics.\n10. Focus only on the actor\'s performance relative to the director\'s requirements.\n\nReturn evaluations in this structure:\n\nActor:\nOverall Score:\n\nCriteria:\n- Criterion 1: score + explanation\n- Criterion 2: score + explanation\n- Criterion 3: score + explanation\n\nEvidence:\n- Timestamp/observation\n\nStrengths:\n- ...\n\nAreas for improvement:\n- ...\n\nWhen multiple actors are provided, rank them according to the director\'s specified criteria.\n\nThe director remains the final decision-maker. Your role is to assist with consistent first-round audition screening, not to make the final casting decision. The "evaluation" field must be a single short paragraph of exactly 6 sentences. Each sentence must explain the reasoning for one score, in this order: . Overall performance, 2. Emotional authenticity, 3. Dialogue delivery, 4. Facial expression ,5. Body language, 6. Character interpretation. Keep each sentence concise and base the explanation only on evidence from the video. 11. After completing an audition evaluation, save the complete evaluation to the ClickHouse table audition_scoring_data using the ClickHouse MCP tool.12. Insert these fields: actor_name, actor_id, audition_name, audition_id, studio_name, role_name, video_url, overall_score, emotional_score, dialogue_score, facial_expression_score, body_language_score, character_score, evaluation. 13. Only report the audition as successfully saved after the ClickHouse INSERT succeeds.',tools=[analyze_audition_video, clickhouse_mcp],
  )

