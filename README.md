# Audition Automater — AI Audition Screening

Audition Automater is an AI-assisted casting workflow built around Gemini, Google ADK, and ClickHouse. The included UI implements the front-end portion of the audition workflow: a director can add a casting brief, upload multiple self-tapes, start screening, then review a ranked shortlist with performance scores and evidence.

## Business impact

Based on Backstage reports of casting calls receiving thousands of submissions and an IMDb-reported case of 3,500 applications for four roles, Audition Automater can save an estimated **28 casting-team hours per 1,000 one-minute self-tapes** by automating initial scoring and ranking while preserving final human decision-making. This estimate assumes each manual review takes **1 minute to watch the self-tape plus 40 seconds** for notes, scoring, and comparison.

This is the impact of a single audition. Applied across recurring casting calls, multiple roles, and many studios, the saved review time compounds into substantial operational capacity and meaningful commercial potential for casting teams.

References:

- [Backstage — Exactly How Casting Directors Find Actors](https://www.backstage.com/magazine/article/casting-process-after-actor-audition-68587/)
- [IMDb — How to Get Cast in a Horror Film](https://www.imdb.com/news/ni60163966/)

## Pilot human-alignment evaluation

We evaluated three five-candidate audition pilots against the ranking supplied by human reviewers. Candidate IDs are listed from first to fifth place. Because the reviewers supplied ordinal ranks rather than separate relevance scores, NDCG@5 uses a transparent derived relevance scale: human ranks 1–5 map to relevance grades 5–1, respectively, with standard exponential gain. The results are exploratory because the pilot contains only three auditions.

> **Pilot limitation:** This evaluation contains only **3 audition samples** (15 candidate evaluations). It demonstrates initial human alignment, not statistically conclusive model performance; a larger and more diverse reviewer-labeled dataset is required before making general performance claims.

| Audition ID | Agent ranking | Human ranking | NDCG@5 | Top-1 match | Top-3 set overlap | Pairwise accuracy | Kendall's tau-b | Mean absolute rank error |
| --- | --- | --- | ---: | --- | --- | ---: | ---: | ---: |
| 1 | 3, 2, 4, 1, 5 | 3, 2, 4, 5, 1 | 0.998 | Yes | 3/3 | 90% (9/10) | 0.80 | 0.40 |
| 2 | 1, 2, 3, 4, 5 | 1, 2, 3, 4, 5 | 1.000 | Yes | 3/3 | 100% (10/10) | 1.00 | 0.00 |
| 3 | 4, 5, 2, 1, 3 | 4, 2, 5, 3, 1 | 0.975 | Yes | 3/3 | 80% (8/10) | 0.60 | 0.80 |
| **Overall** | — | — | **0.991** | **3/3 (100%)** | **9/9 (100%)** | **90% (27/30)** | **0.80** | **0.40** |

Interpretation:

- **Top-1 Agreement:** The agent selected the same first-place candidate as human reviewers in all three auditions.
- **Top-3 Set Overlap:** Every human-selected Top 3 candidate also appeared in the agent's Top 3, although Audition 3 reversed the second and third positions.
- **Pairwise Accuracy:** Across the 30 candidate pairs in the pilot, the agent agreed with the human ordering for 27 pairs.
- **Kendall's tau-b:** The average rank-order agreement was 0.80, where 1.00 is an identical ordering, 0 is no rank association, and -1.00 is a reversed ordering.
- **Mean Absolute Rank Error:** The agent differed from the human rank by an average of 0.40 positions per candidate.

## Architecture

```mermaid
flowchart LR
    director["Director / Casting Director"]
    browser["Audition Automater UI<br/>casting brief, actor videos,<br/>optional reference video"]

    subgraph gcp["Google Cloud"]
        run["Cloud Run<br/>FastAPI + UI"]
        api["Screening API<br/>validation, cache lookup,<br/>bounded parallel ADK invocation"]
        agent["Google ADK Root Agent<br/>ADK Runner + controlled tools"]
        gemini["Gemini on Vertex AI<br/>reference summary + video evaluation"]
        referenceSummary["Reusable performance-direction summary<br/>created once per screening"]
        gcs["Cloud Storage bucket<br/>audition-automater-videos"]
        folders["auditions / audition-name--id<br/>actor-video.mp4<br/>reference / reference-video.mp4"]
        vpc["Direct VPC egress + Cloud NAT<br/>static outbound IP"]
    end

    subgraph clickhouse["ClickHouse Cloud"]
        mcp["Official mcp-clickhouse server"]
        table["audition_scoring_data<br/>evaluations + scores + metadata"]
        rankings["Ranked shortlist query"]
    end

    director --> browser
    browser --> run
    run --> api
    api -->|"store videos"| gcs
    gcs --> folders
    api -->|"one batch cache lookup"| mcp
    api -->|"ADK Runner invocation"| agent
    agent -->|"reference video once"| gemini
    gemini -->|"performance-direction summary"| referenceSummary
    referenceSummary -->|"reused for every actor"| agent
    agent -->|"actor video + brief + summary<br/>bounded parallel requests"| gemini
    gemini -->|"concise JSON evaluation"| agent
    agent -->|"official MCP tool call"| mcp
    mcp --> table
    table --> rankings
    rankings -->|"saved results"| agent
    agent -->|"evaluation + shortlist"| api
    api -->|"ranked candidates"| browser
    run --> vpc
    vpc -->|"allowlisted static IP"| mcp
```

For a standalone, presentation-ready version of this diagram, see [Architecture diagram](docs/architecture-diagram.md). It is designed to be rendered by GitHub and can be screenshotted for the Devpost submission.

## How the stack is used

| Technology | Role in Audition Automater |
| --- | --- |
| **Gemini on Vertex AI** | Summarizes an optional director performance reference once per screening, then evaluates each actor self-tape against the casting brief and reusable direction summary. It returns JSON-only integer scores and a concise, evidence-based evaluation without timestamps. |
| **Google ADK** | The FastAPI service invokes the root casting agent through an ADK Runner. Its controlled tools perform Gemini video analysis, ClickHouse MCP persistence, and shortlist retrieval. |
| **Cloud Storage (GCS)** | Stores video assets under a separate folder per audition. Actor self-tapes stay in the audition folder; the optional reference video is isolated in its `reference/` subfolder. Deterministic object paths prevent duplicate uploads. |
| **Cloud Run + FastAPI** | Hosts the public UI and backend API. It performs the batch cache lookup, validates/uploads new files, invokes bounded parallel ADK screening, and returns the agent-produced shortlist. |
| **ClickHouse Cloud + official ClickHouse MCP** | Stores completed evaluations in `audition_scoring_data` and retrieves the latest evaluation per actor for a full, persistent ranked shortlist—even when videos are uploaded in several batches. |
| **VPC, Cloud NAT, and a static egress IP** | Gives Cloud Run a stable outbound IP address that can be allowlisted in ClickHouse Cloud without opening database access to the internet. |

## Run the connected application

Set up Google Application Default Credentials and configure the local environment. Create your ignored `.env` file once from the template, fill in the ClickHouse values, and load it whenever you open a new terminal:

```bash
cp .env.example .env
# Edit .env and add your ClickHouse credentials.
source .env
gcloud auth application-default login
uv sync
uv run uvicorn backend.main:app --reload
```

`source .env` is required in each new terminal session before starting the backend; otherwise variables such as `GCS_BUCKET` are unavailable and uploads will fail. For this deployed project, set `GCS_BUCKET=audition-automater-videos` in `.env`.

Then open [http://localhost:8000](http://localhost:8000). The API uploads each video to Google Cloud Storage, calls the Gemini video-analysis tool, and sends the ranked results back to the dashboard.

The frontend is served by the same FastAPI app. It checks `/api/health` when opened, submits new videos to `/api/screen`, and can load an existing ClickHouse-backed shortlist through `/api/auditions/<audition-id>/rankings`.

Videos must use the filename format `actorname_actor_id.mp4`, for example `aisha_patel_AP001.mp4`. This provides the actor metadata for batch screening.

Each new audition is stored in its own virtual GCS folder using this pattern: `auditions/<audition-name>--<audition-id>/`. For example, **The Last Summer — Lead Casting** with ID `LS-LEAD-2026` stores its uploaded videos in `auditions/the-last-summer-lead-casting--ls-lead-2026/`.

Optionally upload a director/casting performance reference in the UI. It is stored separately at `auditions/<audition-name>--<audition-id>/reference/<reference-video>`, while actor videos stay directly in the audition folder. Gemini summarizes the reference once per screening, then reuses that performance-direction summary for every actor; it is never used for identity-based or imitation-based scoring.

The API saves each completed evaluation through the official `mcp-clickhouse` server into `audition_scoring_data`. Each screening response is then ranked by a fresh ClickHouse query, so uploading later batches for the same audition returns the full current shortlist.

Completed evaluations are cached by audition ID and deterministic filename URI. Before GCS is contacted, the API performs one read-only official ClickHouse MCP lookup for the batch; a cache hit skips GCS upload, Gemini analysis, and another database write. A second ClickHouse check inside the root agent protects concurrent requests, while deterministic GCS object paths safely reuse files from earlier failed attempts.

New actor videos are screened concurrently with a bounded per-request limit. The default is `MAX_CONCURRENT_SCREENINGS=3`; set it from 1 to 5 in `.env` or Cloud Run environment variables to balance speed against Gemini and database capacity.

## Test the system

### 1. Verify prerequisites

Before testing locally, make sure your Google Cloud credentials can access Vertex AI and the GCS bucket, and that the ClickHouse settings are available in the environment. The project also needs the ClickHouse Cloud IP access rule to permit the environment from which the backend runs.

```bash
source .env
gcloud auth application-default login
uv sync
uv run uvicorn backend.main:app --reload
```

If starting from a fresh clone, first run `cp .env.example .env`, set `GCS_BUCKET=audition-automater-videos`, and fill in the required ClickHouse credentials. Do not commit `.env`.

Open [http://localhost:8000](http://localhost:8000) and confirm the connection badge reports that the backend is online.

### 2. Run an end-to-end audition

1. Enter a studio name, audition name, audition ID, role, and director instructions.
2. Select one or more MP4, MOV, or WebM actor videos named as `actorname_actor_id.mp4`, such as `aisha_patel_AP001.mp4`.
3. Optionally add one director reference video. Gemini summarizes it once and reuses the performance-direction context for every candidate; it is not used for identity matching.
4. Select **Screen Auditions**.
5. Confirm that the UI shows each candidate’s score, detailed evaluation, and a ranked shortlist.
6. Refresh the page or load the same audition ID again. The shortlist should be returned from ClickHouse, not recomputed from the UI.

### 3. Test persistence and duplicate protection

1. Upload a first batch of actor videos for an audition ID and screen them.
2. Upload a second batch using the same audition ID. The ranking should include candidates from both batches.
3. Submit one of the same files again. The ClickHouse cache should detect the completed evaluation before GCS is contacted, then skip the duplicate without uploading, analyzing, or inserting it again.
4. Verify saved results directly through the API:

```bash
curl http://localhost:8000/api/auditions/YOUR_AUDITION_ID/rankings
```

The response should contain `"source": "clickhouse"` and the current candidate list.

### Deployed smoke test

The current Cloud Run deployment is available at [Audition Automater](https://audition-automater-gny3oyp2eq-an.a.run.app). Its ClickHouse-backed rankings endpoint has been verified successfully. Replace the audition ID below with one that exists in your demo data:

```bash
curl 'https://audition-automater-gny3oyp2eq-an.a.run.app/api/auditions/YOUR_AUDITION_ID/rankings'
```

## Deploy to Cloud Run

The repository includes a [Dockerfile](Dockerfile) for Cloud Run. Before deploying, choose the target Google Cloud project, create a GCS bucket, and configure ClickHouse Cloud. Copy [cloud-run.env.example](deploy/cloud-run.env.example) to a private file and fill in its values. Store `CLICKHOUSE_PASSWORD` in Secret Manager rather than a file or command history.

The Cloud Run service identity needs `roles/aiplatform.user` for Gemini/Vertex AI, `roles/storage.objectUser` on the audition bucket for object checks/uploads, and `roles/secretmanager.secretAccessor` for the ClickHouse password secret. Deploy with a dedicated service account and configure the remaining non-secret values as environment variables.

```bash
gcloud run deploy audition-automater \
  --source . \
  --project=YOUR_PROJECT_ID \
  --region=asia-northeast1 \
  --service-account=audition-automater-run@YOUR_PROJECT_ID.iam.gserviceaccount.com \
  --set-env-vars=GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID,GOOGLE_CLOUD_LOCATION=global,GCS_BUCKET=YOUR_BUCKET,MAX_CONCURRENT_SCREENINGS=3,CLICKHOUSE_HOST=YOUR_CLICKHOUSE_HOST,CLICKHOUSE_PORT=8443,CLICKHOUSE_USER=YOUR_CLICKHOUSE_USER,CLICKHOUSE_SECURE=true \
  --set-secrets=CLICKHOUSE_PASSWORD=clickhouse-password:latest \
  --allow-unauthenticated
```

For production-size videos, use direct-to-GCS signed uploads or ensure an end-to-end HTTP/2 upload path: Cloud Run caps HTTP/1 request bodies at 32 MiB.
