# Audition Automater Architecture

```mermaid
flowchart TB
    casting["Director / Casting Director"]
    ui["Audition Automater web UI"]

    subgraph cloud["Google Cloud: agentic-blockbuster"]
        cloudrun["Cloud Run\nFastAPI backend + static UI"]
        orchestration["Audition orchestration\nvalidate files • prevent duplicates\nupload • analyze • rank"]
        adk["Google ADK root casting agent\nADK Runner + controlled tools"]
        vertex["Gemini on Vertex AI\nmultimodal audition analysis"]
        storage["GCS: audition-automater-videos"]
        actors["auditions / <audition-name>--<audition-id> /\n<actor-name>_<actor-id>.mp4"]
        reference["reference /\n<director-performance-reference>.mp4"]
        network["Direct VPC egress + Cloud NAT\nstatic allowlisted IP"]
    end

    subgraph database["ClickHouse Cloud"]
        officialmcp["Official mcp-clickhouse"]
        scoring["audition_scoring_data\nactor metadata • video URL\nstructured scores • evaluation • timestamp"]
        shortlist["Latest score per actor\nranked shortlist"]
    end

    casting -->|"casting brief + videos"| ui
    ui -->|"POST /api/screen"| cloudrun
    cloudrun --> orchestration
    orchestration -->|"upload idempotently"| storage
    storage --> actors
    storage --> reference
    orchestration -->|"ADK Runner invocation"| adk
    adk -->|"actor video + optional reference\n director instructions"| vertex
    vertex -->|"JSON performance evaluation"| adk
    adk --> orchestration
    orchestration -->|"runtime MCP calls"| officialmcp
    officialmcp --> scoring
    scoring --> shortlist
    shortlist -->|"GET /api/auditions/{id}/rankings"| cloudrun
    cloudrun -->|"ranked results + evidence"| ui
    cloudrun --> network
    network -->|"secure outbound connection"| officialmcp
```

## Submission narration

1. A casting director creates an audition and uploads several self-tapes, plus an optional reference performance that clarifies the intended direction.
2. The Cloud Run backend creates a structured GCS folder for the audition and skips files that already exist.
3. The Google ADK root agent is invoked through an ADK Runner for every self-tape. Its controlled tool asks Gemini on Vertex AI to evaluate the tape against the brief and optional reference, returning structured scores and written evidence.
4. The same root-agent invocation uses the official ClickHouse MCP server at runtime to persist results and query the latest score for every actor in the audition.
5. The UI returns a persistent ranked shortlist. Additional upload batches enrich the same shortlist without losing earlier evaluated candidates.

## Security and reliability highlights

- Cloud Run uses a dedicated service account; ClickHouse password is retrieved from Secret Manager.
- Cloud Run egress travels through VPC/NAT using a static IP allowlisted in ClickHouse Cloud.
- Actor filenames provide deterministic metadata; object names and database checks prevent duplicate uploads and score records.
- The reference performance is optional and treated as creative direction, not identity matching or imitation scoring.
