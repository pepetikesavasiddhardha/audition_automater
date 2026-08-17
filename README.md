# Audition Automater — AI Audition Screening

Audition Automater is an AI-assisted casting workflow built around Gemini, Google ADK, and ClickHouse. The included UI implements the front-end portion of the audition workflow: a director can add a casting brief, upload multiple self-tapes, start screening, then review a ranked shortlist with performance scores and evidence.

## Run the connected application

Set up Google Application Default Credentials and configure a GCS bucket:

```bash
export GOOGLE_CLOUD_PROJECT=project-name
export GCS_BUCKET=your-audition-uploads-bucket
gcloud auth application-default login
uv sync
uv run uvicorn backend.main:app --reload
```

Then open [http://localhost:8000](http://localhost:8000). The API uploads each video to Google Cloud Storage, calls the Gemini video-analysis tool, and sends the ranked results back to the dashboard.

The frontend is served by the same FastAPI app. It checks `/api/health` when opened, submits new videos to `/api/screen`, and can load an existing ClickHouse-backed shortlist through `/api/auditions/<audition-id>/rankings`.

Videos must use the filename format `actorname_actor_id.mp4`, for example `aisha_patel_AP001.mp4`. This provides the actor metadata for batch screening.

Each new audition is stored in its own virtual GCS folder using this pattern: `auditions/<audition-name>--<audition-id>/`. For example, **The Last Summer — Lead Casting** with ID `LS-LEAD-2026` stores its uploaded videos in `auditions/the-last-summer-lead-casting--ls-lead-2026/`.

Optionally upload a director/casting performance reference in the UI. It is stored separately at `auditions/<audition-name>--<audition-id>/reference/<reference-video>`, while actor videos stay directly in the audition folder. Gemini uses this reference to understand the intended performance direction, never as a template for identity-based or imitation-based scoring.

The API saves each completed evaluation through the official `mcp-clickhouse` server into `audition_scoring_data`. Each screening response is then ranked by a fresh ClickHouse query, so uploading later batches for the same audition returns the full current shortlist.

Uploads are idempotent: an actor video is stored at its original filename inside the audition folder, so a file with the same name is not uploaded twice. Before insertion, the API also checks ClickHouse for the same `audition_id`, `actor_id`, and GCS video URL; duplicate evaluations are not inserted.

Copy [.env.example](.env.example) to `.env` as a record of the required deployment configuration; export its values in your shell or deployment environment before starting the app.
