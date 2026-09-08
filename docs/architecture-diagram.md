# Audition Automater Architecture

```mermaid
flowchart TB
    casting["Director / Casting Director"]
    ui["Audition Automater web UI"]

    subgraph cloud["Google Cloud: agentic-blockbuster"]
        cloudrun["Cloud Run\nFastAPI backend + static UI"]
        orchestration["Audition orchestration\nvalidate/cache files • bounded parallel screening\ninvoke agent • return shortlist"]
        adk["Google ADK root casting agent\nADK Runner + controlled tools"]
        vertex["Gemini on Vertex AI\nreference summary + audition analysis"]
        referenceSummary["Reusable performance-direction summary\ncreated once per screening"]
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
    orchestration -->|"one batch cache lookup"| officialmcp
    orchestration -->|"ADK Runner invocation"| adk
    adk -->|"reference video once"| vertex
    vertex -->|"performance-direction summary"| referenceSummary
    referenceSummary -->|"reused for every actor"| adk
    adk -->|"actor video + brief + summary\nbounded parallel requests"| vertex
    vertex -->|"concise JSON evaluation"| adk
    adk -->|"evaluation + shortlist"| orchestration
    adk -->|"runtime MCP calls"| officialmcp
    officialmcp --> scoring
    scoring --> shortlist
    shortlist -->|"saved rankings"| adk
    cloudrun -->|"ranked results + evidence"| ui
    cloudrun --> network
    network -->|"secure outbound connection"| officialmcp
```

## Submission narration

1. A casting director creates an audition and uploads several self-tapes, plus an optional reference performance that clarifies the intended direction.
2. Before GCS is contacted, the backend runs one read-only ClickHouse MCP cache lookup for the batch. Completed audition ID + filename entries skip upload, Gemini analysis, and another database write; new files are stored in the structured GCS folder.
3. When supplied, Gemini summarizes the optional reference video once. The Google ADK root agent then reuses that performance-direction summary with the brief for every self-tape, returning concise JSON scores and evidence-based evaluations without timestamps.
4. Three actor evaluations run concurrently by default (configurable from one to five). Each root-agent invocation uses the official ClickHouse MCP server at runtime to persist results, then query the latest score for every actor in the audition.
5. The UI returns a persistent ranked shortlist. Additional upload batches enrich the same shortlist without losing earlier evaluated candidates.

## Security and reliability highlights

- Cloud Run uses a dedicated service account; ClickHouse password is retrieved from Secret Manager.
- Cloud Run egress travels through VPC/NAT using a static IP allowlisted in ClickHouse Cloud.
- Actor filenames provide deterministic metadata; object names and database checks prevent duplicate uploads and score records.
- The reference performance is optional, summarized once per screening, and treated as creative direction—not identity matching or imitation scoring.
