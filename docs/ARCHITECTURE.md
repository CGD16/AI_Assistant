# CGD: Technical Architecture Blueprint

Status: design baseline, 2026-12-28. No application code exists yet.
Naming: **CGD** is the name of the project, the assistant and the Python package (`cgd`). The displayed name can be changed with `CGD_ASSISTANT_NAME`.

**How to read the evidence in this document**

| Mark | Meaning |
|---|---|
| **[M]** | Measured on the target machine on 2026-12-28 (method and raw figures: [Appendix A](#appendix-a-measurements)) |
| **[S]** | Taken from a source listed in [Appendix B](#appendix-b-sources) |
| **[E]** | Engineering estimate; to be replaced by a measurement in the named phase |

Scope labels: **Essential** (needed for a usable assistant), **Optional** (useful, add on demand), **Future** (deliberately deferred).

## Contents

1. [Executive summary](#1-executive-summary)
2. [High-level architecture](#2-high-level-architecture)
3. [Detailed architecture diagram](#3-detailed-architecture-diagram)
4. [Layer-by-layer components](#4-layer-by-layer-components)
5. [Internal module architecture](#5-internal-module-architecture)
6. [Communication architecture](#6-communication-architecture)
7. [Data flows and sequence diagrams](#7-data-flows-and-sequence-diagrams)
8. [Agent and orchestration architecture](#8-agent-and-orchestration-architecture)
9. [Memory and knowledge architecture](#9-memory-and-knowledge-architecture)
10. [Audio and real-time voice](#10-audio-and-real-time-voice)
11. [Multimodal perception](#11-multimodal-perception)
12. [Technology stack](#12-technology-stack)
13. [LLM deployment and GPU strategy](#13-llm-deployment-and-gpu-strategy)
14. [Tool integration](#14-tool-integration)
15. [Security and permissions](#15-security-and-permissions)
16. [Observability and reliability](#16-observability-and-reliability)
17. [Development roadmap](#17-development-roadmap)
18. [Python project structure](#18-python-project-structure)
19. [Interfaces and data models](#19-interfaces-and-data-models)
20. [Decisions and trade-offs](#20-decisions-and-trade-offs)
21. [First implementation plan](#21-first-implementation-plan)

---

## 1. Executive summary

CGD is a **local, single-user, modular monolith**: one asynchronous Python process (the *daemon*) that owns all state, plus thin clients (terminal, app window, browser, later voice) that connect over one WebSocket protocol. Model inference runs outside the process in Ollama.

The decisions that shape everything else:

1. **One main model: `qwen3.5:27b` (Q4_K_M) through Ollama.** It covers chat, tool calling, reasoning and vision, so no second LLM is needed. With a 32k context it runs entirely on the GPU, uses about 19 GB of VRAM and generates about 48 tokens/s **[M]**.
2. **The LLM proposes, code disposes.** The model can only emit tool-call *requests*. A deterministic permission engine, outside the model's influence, decides whether they run.
3. **One agent loop, not many agents.** A single 24 GB GPU executes one large generation at a time, so parallel agents add latency and coordination errors, not throughput.
4. **The prompt prefix is a performance budget.** A cold 22.8k-token prompt takes 7.5 s to first token; with its prefix cached it takes 0.2 s **[M]**. Prompt layout, tool lists and background jobs are designed around keeping that cache warm.
5. **SQLite is the only database.** Relational data, full-text search (FTS5) and vectors share one file and one transaction. Exact search over 50,000 vectors of 1,024 dimensions took 43 ms **[M]**, so a vector server solves no present problem.
6. **Cascaded voice pipeline** (VAD → STT → LLM → TTS). It keeps tool use, permissions and memory identical for voice and text. Expected end-of-speech to first audio is about 1.3 s **[E]**, built mostly from measured parts.
7. **Proactivity is notification, not action.** Background events may inform or suggest. They never obtain permissions the user did not grant beforehand.

### Main limitations to accept

- **One generation at a time.** A long background task competes with live conversation. This is handled by priority and preemption, not hidden.
- **Thinking mode is not free.** With thinking enabled, a simple train-arrival question consumed all 2,500 allowed tokens (52 s) without producing an answer **[M]**. Thinking is therefore off by default and always bounded.
- **A 27B local model makes planning mistakes** that large cloud models make less often. Compensation comes from small tool sets, validated arguments, step limits and human approval.
- **GNOME on Wayland restricts desktop automation** by design. Screen capture works through portals; generic control of arbitrary applications remains fragile.
- **Prompt injection cannot be solved at the model level.** The architecture limits the damage; it does not claim to prevent the attempt.

## 2. High-level architecture

```mermaid
flowchart TB
    User((User))
    subgraph Clients["Clients (thin, no business logic)"]
        CLI["Terminal client"]
        Voice["Voice client"]
        Web["App window and browser"]
    end
    subgraph Daemon["cgd daemon (one asyncio process)"]
        API["API: WebSocket + REST"]
        Core["Orchestrator and agent loop"]
        Perm["Permission engine"]
        Mem["Memory and knowledge"]
        Tools["Tool runtime"]
        Sched["Events, jobs, notifications"]
        DB[("SQLite: relational + FTS5 + vectors")]
    end
    subgraph Inference["Inference"]
        Ollama["Ollama: qwen3.5:27b (GPU)"]
        Cloud["Cloud model (optional, off by default)"]
    end
    subgraph World["Digital environment"]
        OS["Files, apps, GNOME"]
        Net["Web"]
        Svc["Calendar, mail, Home Assistant"]
    end
    User <--> Clients
    Clients <-->|typed events| API
    API <--> Core
    Core <--> Mem
    Core --> Perm --> Tools
    Core <--> Ollama
    Core -.->|explicit opt-in| Cloud
    Tools --> OS & Net & Svc
    Sched --> Core
    Mem <--> DB
    Core <--> DB
    Sched <--> DB
```

**Process boundaries.** There are exactly five kinds of process, each separate for a specific reason:

| Process | Why it is separate |
|---|---|
| `cgd` daemon | Owns state and policy; must survive a client crash |
| Ollama | Existing server; GPU crashes and model loads must not take down the daemon |
| Voice client | Real-time audio must not stutter when the daemon is busy; holds the microphone and speech models |
| Embedding worker | Holds PyTorch, so the daemon stays small; can be stopped to release GPU memory |
| Tool sandbox (per call) | Runs untrusted commands and code with reduced rights, then exits |

This is not a microservice architecture: there is one deployable codebase, one database and one owner of business logic.

## 3. Detailed architecture diagram

```mermaid
flowchart TB
    subgraph VC["Voice client process"]
        MIC["Mic capture (PipeWire, echo cancelled)"] --> VAD["Silero VAD"]
        MIC --> WW["Wake word"]
        VAD --> TURN["Turn manager"]
        WW --> TURN
        TURN --> STT["Whisper large-v3-turbo"]
        SEG["Sentence segmenter"] --> TTS["TTS (Qwen3-TTS, fallback Piper)"] --> PLAY["Playback buffer"]
        TURN -->|barge-in| PLAY
    end
    subgraph D["cgd daemon"]
        WS["Session gateway"]
        subgraph ORCH["Orchestration"]
            TM["Turn / task state machine"]
            CTX["Context builder"]
            LOOP["Agent loop"]
            WF["Workflow runner"]
        end
        subgraph LLMG["Model gateway"]
            ROUTE["Profile router"]
            GATE["GPU gate: priority + preemption"]
            AD["Adapters: Ollama / cloud"]
        end
        subgraph SEC["Policy"]
            PE["Permission engine"]
            TAINT["Taint tracker"]
            APPR["Approval broker"]
            AUD["Audit log"]
        end
        subgraph TR["Tool runtime"]
            REG["Registry"]
            DISP["Dispatcher"]
            SBX["Sandbox: bubblewrap"]
            MCPC["MCP client"]
        end
        subgraph MEM["Memory"]
            RET["Hybrid retriever"]
            EXT["Extractor / consolidator"]
            ING["Document ingestion"]
        end
        subgraph PRO["Proactive"]
            SRC["Event sources"]
            JOBS["Durable job queue"]
            NOTI["Notification policy"]
        end
        BUS["In-process event bus"]
        DB[("cgd.db")]
        BLOB[("Blob directory")]
    end
    STT -->|input.text| WS
    WS -->|text deltas| SEG
    WS <--> TM
    TM --> CTX --> LOOP
    LOOP <--> ROUTE --> GATE --> AD
    LOOP -->|proposed call| PE
    PE <--> TAINT
    PE <--> APPR
    APPR <--> WS
    PE -->|allowed| DISP
    REG --> DISP
    DISP --> SBX & MCPC
    DISP -->|result + provenance| LOOP
    PE --> AUD
    DISP --> AUD
    WF --> LOOP
    RET --> CTX
    LOOP --> EXT
    ING --> DB
    SRC --> JOBS --> WF
    JOBS --> NOTI --> WS
    ORCH -.-> BUS
    BUS -.-> EXT
    MEM <--> DB
    AUD --> DB
    JOBS <--> DB
    TR --> BLOB
```

Solid arrows are awaited calls. Dotted arrows are fire-and-forget domain events: losing one must never corrupt state.

## 4. Layer-by-layer components

### 4.1 User interaction layer

**Decision: independent clients, one interaction protocol.** Each client captures input and renders output in its own way, but all speak the same typed events ([section 6.2](#62-client-protocol)). A single universal UI would force voice and terminal into one design; separate backends would duplicate session and approval logic.

| Client | Scope | Notes |
|---|---|---|
| Terminal | Essential, Phase 1 | Fastest way to exercise the core; also the first approval UI |
| Voice | Essential, Phase 3 | Separate process; approvals fall back to a visible channel |
| Web UI | Essential, Phase 1 | Served by the daemon on loopback; best place for approvals, task history and memory editing |
| GNOME integration | Optional | Notifications with action buttons, a global hotkey, a small shell extension for the active window |
| Mobile | Future | The web UI over a private VPN such as WireGuard; never a port open to the internet |
| Camera, screen | Optional, Phase 7 | Not clients: they are tools that return an image artifact |

A *session* is a conversation and is independent of a *connection*. You can begin by voice and approve an action in the terminal, because both connections can attach to one session.

### 4.2 Audio processing layer

Capture, wake word, voice activity, turn-taking, transcription, synthesis and playback. It exchanges only text and control events with the daemon, so speech engines are replaceable without touching the core. Details: [section 10](#10-audio-and-real-time-voice).

### 4.3 Intelligence and reasoning layer

| Component | Responsibility | Explicitly not responsible for |
|---|---|---|
| Model gateway | Streaming inference behind one interface, timeouts, usage accounting | Conversation state |
| Profile router | Maps a purpose (`chat`, `reason`, `vision`, `background`) to model and parameters | Understanding the request |
| GPU gate | One generation at a time, priority, preemption | Prompt content |
| Context builder | Assembles the prompt within a token budget, in cache-friendly order | Calling the model |

The LLM is a *stateless function* from messages and tool schemas to a stream of text or tool calls. Conversation history, plans, permissions, retries and limits live in ordinary code. Replacing the model therefore changes an adapter and a prompt, not the application.

### 4.4 Orchestration and agent layer

A state machine for turns and tasks, one agent loop, and later a workflow runner for long tasks. Details: [section 8](#8-agent-and-orchestration-architecture).

### 4.5 Memory and knowledge layer

Five memory types over one SQLite file, with provenance and confidence on every remembered fact. Details: [section 9](#9-memory-and-knowledge-architecture).

### 4.6 Tool and integration layer

Typed Python functions by default, MCP for third-party integrations, all behind one registry and one permission engine. Details: [section 14](#14-tool-integration).

### 4.7 Multimodal perception layer

On-demand conversion of screens, images and documents into text plus a stored artifact. The main model already accepts images. Details: [section 11](#11-multimodal-perception).

### 4.8 Proactive intelligence layer

```mermaid
flowchart LR
    A["Sources: timers, calendar, mail, systemd, watched URLs, git repos"] --> B["Normalise + deduplicate"]
    B --> C{"Rule match?"}
    C -->|no| X["Drop, count"]
    C -->|yes| D["Score: urgency, relevance, confidence"]
    D --> E{"Notification policy"}
    E -->|interrupt| N["Notify now"]
    E -->|digest| G["Add to digest"]
    E -->|suppress| L["Log only"]
    N --> F["Feedback: opened, dismissed, muted"]
    G --> F
    F --> E
```

- **Event detection.** Prefer push (D-Bus signals, IMAP IDLE, Home Assistant WebSocket) over polling. Pollers store a cursor (ETag, UID, commit hash) so that a restart neither repeats nor loses events.
- **Background workers.** Asyncio tasks in the daemon that take jobs from a durable SQLite table. CPU-heavy work goes to a process pool.
- **Scheduling.** A `jobs` table with `run_at`, a recurrence rule and a time zone. On start, overdue jobs follow a per-job misfire policy: run once, skip, or ask.
- **Trigger conditions.** Deterministic rules run first and are cheap. The LLM is consulted only for events that pass the rules and require judgement, such as whether a mail is important.
- **Avoiding notification fatigue.** A hard daily budget for interruptions, quiet hours, a cooldown per topic, deduplication by event key, and a digest as the *default* destination. Calendar reminders and system failures are exempt from the budget, not from quiet-hour rules unless marked critical.
- **Preference learning.** Dismissals and mutes adjust per-source weights. The change is visible and reversible; no opaque model is trained.
- **Recurring task recognition.** Count similar completed tasks by tool sequence and time pattern. After three similar occurrences, *suggest* a schedule; never create one silently.

**Implemented so far** (`domain/schedule.py`, `tools/schedule.py`, `api/scheduler.py`, table `scheduled`): reminders and scheduled tasks. Event sources, scores, budget and digest do not exist yet.

- **Rules.** A `Rule` is a time of the clock on the wall plus one day, weekdays or a day of the month. `next_after` calculates the next time in UTC, so a change to summer time moves nothing: a time that is left out comes an hour later, one that exists twice counts once. The model only passes on what was said, such as `tomorrow` or `in_minutes`.
- **No duplicates, nothing lost.** `next_at` is stored. It moves on when a reminder is told or a task has begun, before the model works, so a crash does not repeat it. `told_at` stays until the user confirms it, so the page shows it after a restart as well.
- **The clock** is asked every 10 seconds instead of sleeping until the next time, because the timer of the event loop stands still while the computer sleeps.
- **Misfire policy.** Reminders are told once, with the latest time they were due. Tasks begin up to 12 hours late. After that, a single one is reported as missed, and a regular one is skipped.
- **Presence.** `tools/presence.py` asks GNOME for the lock and for the time since the last input. A task may bring windows to the front, and what the user types at that moment would end up there. If GNOME does not answer, the task begins; Human Override still applies.
- **The scheduler is one more client** of the orchestrator. It learns from the same events that an approval is needed or an answer is complete. Notifications go through `notify-send`, replace each other within one task, and never contain results.
- **A fresh context.** `submit(..., unattended=True)` leaves out earlier answers of the conversation, which the model could repeat as if they were new, and ends the grants of the session.

**Boundary between proactive and autonomous.** This is enforced in code, not by prompt:

| Allowed without asking | Requires a standing grant | Never |
|---|---|---|
| Observe configured sources, compute, notify, prepare a draft | A specific action, on a specific target, within a specific schedule, with an expiry date | Creating its own grants, widening scope, starting tasks that start further background tasks |

A background job has its own principal (`job:<id>`) and starts with read-only permissions. If it needs more, it stops in `WAITING_APPROVAL` and notifies you.

Of this, `Exposure.is_unattended` is implemented: `_alone` in `policy/engine.py` turns everything that would be allowed in a chat into a question if it sends, closes, or changes something that exists, and refuses planning and remembering. Standing grants do not exist yet, so such a task needs the user every time. Planning itself is an action of its own kind (`Action.schedules`). It is allowed if one of the last two messages asks for it, otherwise the user is asked, because a page could order something for a time at which nobody is watching.

## 5. Internal module architecture

```mermaid
flowchart TD
    app["app (composition root)"] --> api & orchestrator & memory & tools & llm & events & storage & policy
    api --> orchestrator
    orchestrator --> ports["domain: models + ports"]
    memory --> ports
    tools --> ports
    llm --> ports
    policy --> ports
    events --> ports
    storage --> ports
    api --> ports
    voice["voice client"] --> protocol["protocol: wire events"]
    api --> protocol
    cli["terminal client"] --> protocol
```

**Dependency rules** (checked automatically with `import-linter`):

1. `domain` imports only the standard library and Pydantic.
2. Feature modules import `domain`, never each other. The orchestrator receives implementations through ports.
3. Only `app` knows concrete classes. It constructs everything in one readable function; no dependency-injection framework is needed.
4. Clients import only `protocol`. They cannot reach into the daemon.
5. Only `storage` contains SQL.

| Module | Owns | Public surface |
|---|---|---|
| `domain` | Entities, enums, ports | `ChatModel`, `Tool`, `MemoryStore`, `Clock`, events |
| `orchestrator` | Turns, tasks, agent loop, context | `submit()`, `cancel()`, `resume()` |
| `llm` | Gateway, profiles, GPU gate, adapters | `ChatModel` implementation |
| `policy` | Risk rules, grants, approvals, taint | `authorize()` |
| `tools` | Registry, dispatcher, sandbox, integrations | `list_for()`, `execute()` |
| `memory` | Retrieval, extraction, ingestion | `recall()`, `remember()`, `forget()` |
| `events` | Bus, jobs, notification policy | `publish()`, `schedule()` |
| `storage` | Connection, migrations, repositories | Repository classes |
| `perception` | Screen, image and document conversion | Registered as tools |

## 6. Communication architecture

### 6.1 Mechanism per boundary

| Boundary | Mechanism | Reason |
|---|---|---|
| Module to module | Direct `await` on a typed port | Fastest, type-checked, stack traces stay intact |
| Side effects that must not block a turn | In-process event bus | Decouples logging, memory extraction and UI updates |
| Work that must survive a restart | SQLite job table | Durable and transactional with the state it changes |
| Client to daemon, conversation | WebSocket | Bidirectional: deltas, cancellation and approvals interleave |
| Client to daemon, administration | REST | Listing tasks, editing memories, uploading files |
| Daemon to Ollama | HTTP streaming | Ollama's native API; closing the stream cancels generation |
| Daemon to third-party tools | MCP over stdio or HTTP | Standard, separate process, crash isolation |
| Desktop | D-Bus and portals | The supported mechanism on GNOME/Wayland |

**Rejected for now:** Redis, RabbitMQ, NATS, Celery and Temporal. Each addresses several machines or many workers. Here one process and one GPU are the constraint, and a broker would introduce a second source of truth. Revisit when a second machine must execute jobs.

**Event bus versus job table.** If losing the message at a crash is acceptable, use the bus. If not, write a row in the same transaction as the state change. No third option is needed.

**Backpressure.** Every queue is bounded. Text deltas to a slow client are coalesced. Audio frames are dropped oldest-first with a counter, because late audio is worthless.

### 6.2 Client protocol

Defined in `cgd/protocol.py`. Messages are JSON objects with a `type`.

| Direction | Types |
|---|---|
| Client → service | `session.attach`, `input.text`, `task.cancel`; `approval.decide`, `approval.say`, `step.undo`; later `input.image`, `playback.truncated` |
| Service → client | `session.snapshot`, `task.started`, `task.thinking`, `text.delta`, `task.step`, `task.finished`, `sessions.changed`, `error`; later `notification` |

**Reconnecting works through snapshots, not sequence numbers.** On `session.attach`, the service sends all finished turns plus the text of a running answer, and registers the client in the same step. Later deltas therefore continue without a gap or a duplicate, and the service needs no replay buffer. An answer continues when its client disconnects. A client that reads too slowly is disconnected and catches up through a new snapshot.

## 7. Data flows and sequence diagrams

Error handling shared by all scenarios: every error carries a stable `code`, a user-readable message and `retryable`. Every task ends in exactly one terminal state, and that state is persisted before the client is told.

### 7.1 Scenario A: normal voice conversation

```mermaid
sequenceDiagram
    actor U as User
    participant V as Voice client
    participant O as Orchestrator
    participant L as Ollama
    U->>V: speaks
    V->>V: VAD detects start and end of speech
    V->>V: Whisper transcribes the utterance
    V->>O: input.text (modality voice)
    O->>O: persist message, build context
    O->>L: chat stream, thinking off
    loop until finished
        L-->>O: token delta
        O-->>V: text.delta
        V->>V: complete sentence goes to TTS
        V-->>U: audio
    end
    O-->>V: text.done
    opt user interrupts
        U->>V: speaks during playback
        V->>V: stop playback, flush buffer
        V->>O: task.cancel + playback.truncated (text heard)
        O->>L: close stream
        O->>O: store only the text that was heard
    end
```

- **Data:** `Utterance(text, language, confidence, t_start, t_end)` → `Message` → `TextDelta` → audio chunks.
- **States:** voice `IDLE → LISTENING → TRANSCRIBING → THINKING → SPEAKING → LISTENING`; task `RECEIVED → RUNNING → COMPLETED | CANCELLED`.
- **Errors:** empty or very low-confidence transcript: ignore silently, since it is usually noise. LLM timeout: a short spoken failure message from a pre-rendered file. TTS failure: show the text on screen.

### 7.2 Scenario B: memory retrieval

```mermaid
sequenceDiagram
    actor U as User
    participant O as Orchestrator
    participant R as Retriever
    participant D as SQLite
    participant L as Ollama
    U->>O: "What did we decide about the backup?"
    O->>R: recall(query, budget)
    par
        R->>D: FTS5 keyword search
    and
        R->>D: vector search
    end
    R->>R: rank fusion, filters, optional rerank
    R-->>O: snippets with source, date, confidence
    O->>L: prompt with snippets marked as data
    alt evidence is sufficient
        L-->>O: answer with source references
    else more is needed
        L-->>O: tool call search_memory(query, time range)
        O->>R: second, targeted search
        R-->>O: snippets
        O->>L: continue
        L-->>O: answer, or "I have no record of that"
    end
    O-->>U: answer
```

- **Data:** `MemoryQuery(text, kinds, since, until, limit)` → `list[MemoryHit]`.
- **States:** `RECEIVED → RUNNING → COMPLETED`; retrieval is a recorded step.
- **Errors:** embedding model unavailable: keyword search only, flagged `degraded`. No hit above the threshold: pass an explicit "no results" note, since silence invites invention.

### 7.3 Scenario C: tool execution

```mermaid
sequenceDiagram
    actor U as User
    participant O as Agent loop
    participant P as Permission engine
    participant T as Tool runtime
    participant L as Ollama
    U->>O: "Move the PDFs in Downloads to Archive"
    O->>L: messages + tool schemas
    L-->>O: tool call move_files(...)
    O->>O: validate arguments with Pydantic
    O->>P: authorize(call, principal, taint)
    alt allowed by policy
        P-->>O: allow
    else approval needed
        P-->>U: approval.request with exact effects
        U-->>P: approve once
        P-->>O: allow (bound to the argument hash)
    else denied
        P-->>O: deny + reason
        O->>L: tool result "denied"
    end
    O->>T: execute(call, idempotency key)
    T->>T: run with timeout, record undo data
    T-->>O: ToolResult
    O->>O: check postcondition
    O->>L: tool result as data
    L-->>U: summary
```

- **Data:** `ToolCall` → `Decision` → `ToolResult(status, content, artifacts, provenance, undo)`.
- **States:** `RUNNING → WAITING_APPROVAL → RUNNING → COMPLETED`.
- **Errors:** invalid arguments go back to the model with the validation message, at most twice. A timeout on a read-only tool is retried once. A timeout on a mutating tool yields status `unknown` and triggers a state check, never a blind retry.

### 7.4 Scenario D: complex multi-step task

```mermaid
sequenceDiagram
    actor U as User
    participant W as Workflow runner
    participant L as Ollama
    participant T as Tool runtime
    participant D as SQLite
    U->>W: "Compare three NAS systems and write a report"
    W->>L: create plan (JSON schema)
    L-->>W: Plan with steps and dependencies
    W->>W: validate: tools exist, no cycles, within limits
    W-->>U: show plan, ask to start
    U-->>W: start
    loop each ready step
        W->>D: step RUNNING
        W->>L: agent loop with step goal + needed inputs only
        L-->>W: tool calls
        W->>T: authorised execution
        T-->>W: results as artifacts
        W->>D: step DONE + result (checkpoint)
        opt step failed
            W->>L: revise remaining plan (max 2 revisions)
        end
    end
    W->>L: synthesise from step results
    W-->>U: report + sources + steps that failed
```

- **Data:** `Plan(steps: list[PlanStep])`, `StepResult(summary, artifact_ids)`. Steps pass *summaries and artifact references*, not raw pages, which keeps the context small.
- **States:** task `PLANNING → WAITING_APPROVAL → RUNNING ⇄ PAUSED → COMPLETED | PARTIAL | FAILED | CANCELLED`; step `PENDING → RUNNING → DONE | FAILED | SKIPPED`.
- **Errors:** after a crash, completed steps are not repeated. A step found `RUNNING` is re-executed only if all its tool calls were read-only or idempotent; otherwise the task pauses and asks.

### 7.5 Scenario E: proactive notification

```mermaid
sequenceDiagram
    participant S as Source (mail)
    participant J as Job worker
    participant P as Notification policy
    participant L as Ollama
    participant N as Notifier
    actor U as User
    S->>J: new message (UID)
    J->>J: insert event, unique key prevents duplicates
    J->>J: rules: sender, keywords, thread
    alt clear from rules
        J->>P: candidate with score
    else needs judgement
        J->>L: classify (background priority, no tools)
        L-->>J: importance + reason (JSON schema)
        J->>P: candidate with score
    end
    P->>P: quiet hours, budget, cooldown
    alt interrupt
        P->>N: notify
        N->>U: desktop notification with reason
        U-->>P: open / dismiss / mute
    else digest or suppress
        P->>P: queue or log
    end
```

- **Data:** `ExternalEvent(source, key, occurred_at, payload_ref)` → `Candidate(score, reason)` → `Notification`.
- **States:** event `NEW → EVALUATED → NOTIFIED | DIGESTED | SUPPRESSED`.
- **Errors:** source unreachable: exponential backoff, and one notification only after a sustained outage. The classifier has **no tools**, so a malicious mail can at worst cause a wrong importance score.

## 8. Agent and orchestration architecture

### 8.1 Components

| Component | Responsibility | Phase |
|---|---|---|
| Orchestrator | Accepts input, creates tasks, owns the state machine, streams events | 1 |
| Context manager | Token budget, prompt order, history compaction | 1 |
| Agent runtime | The model ↔ tool loop with limits | 2 |
| Tool registry and dispatcher | Tool metadata, validation, execution | 2 |
| Permission manager and approval broker | Decisions and human approval | 2 |
| Task planner and workflow runner | Explicit plans, checkpoints, resume | 5 |
| Specialised agents | Configurations of the same runtime (prompt, tools, limits) | 5 |

### 8.2 How a request is routed

The obvious design, an LLM classifier in front of everything, is **not** recommended. In a small trial it added 0.6–0.8 s per request and labelled a multi-step report request as a simple tool call **[M]** (three samples, so an indication and not a benchmark). Its different prompt may also displace the conversation's cached prefix.

Instead, code handles what code can decide, and the main model decides the rest *within* the conversation by choosing a tool or answering:

```mermaid
flowchart TD
    A["Input"] --> B{"Control command? stop, cancel, approve"}
    B -->|yes| C["Handle in code"]
    B -->|no| D["Cheap memory recall, always"]
    D --> E["Main model with a small tool set"]
    E --> F{"Model output"}
    F -->|text| G["1. direct answer / 2. answer from memory"]
    F -->|search tools| H["3. external information"]
    F -->|action tools| I["5. tool execution"]
    F -->|start_task tool| J["6. workflow, may use 4. specialised profile"]
    H & I --> K{"Permission engine"}
    K -->|allow| L["Execute, return result to model"] --> E
    K -->|ask| M["7. escalate to user"] --> E
    K -->|deny| N["7. reject with reason"] --> E
```

| Outcome | Who decides | Signal |
|---|---|---|
| 1. Direct answer | Model | Emits text, no tool call |
| 2. Memory | Code, then model | Recall runs on every turn; the model may search deeper with `search_memory` |
| 3. External information | Model | Calls `web_search` or `fetch_url` |
| 4. Specialised agent | Workflow runner | Plan step names a profile such as `research` |
| 5. Tools | Model proposes, policy decides | Tool call |
| 6. Workflow | Model or user | `start_task` tool or an explicit command; also *forced by code* when a turn exceeds its step limit |
| 7. Reject or escalate | Policy engine only | Risk class, scope, taint |

**Implemented: planning and checking** (`orchestrator/reasoning.py`, `domain/reflection.py`, `domain/evidence.py`). This is a layer around the agent loop, not the workflow runner of phase 5: a plan is not saved on disk.

- `needs_plan` decides with patterns, for the reason given above. Only then, one more request asks for a plan as JSON. It has the same system prompt, tools and history as the task, so Ollama reuses its cache: first token after 0.4 s, 10 to 13 s in all **[M]**. The plan follows the question as a message of the assistant. It is no evidence and grants nothing, since the policy only looks at messages of the user. Without a usable plan after 25 s, the task begins without one.
- `_write` shows text without numbers at once and sentences with numbers when `Checker` has found nothing. For larger tasks, and if a gap is already known from the steps, the whole draft is held back, so that speech output never reads something that is then withdrawn.
- `Evidence` collects amounts, dates and times from the question, the conversation and all results. German and English spellings and rounded values are equal. Lines marked with (?) are kept apart. The check only applies if something was read for this answer, as general knowledge has no source here.
- Equations and weekdays are computed, with or without sources.
- A click on an entry has the code `UNCONFIRMED` if the fingerprint has changed, but neither the new view nor the title shows most of the words of the entry. It then does not count as done, neither in the action log nor for the answer.
- After a larger task or three sources, the model reviews its draft once, as JSON: first the state of every part of the question, then problems. An empty result takes 0.5 s **[M]**. Without the list of parts, it overlooked in a test that one of three bills did not exist **[M]**.
- A draft goes back once, twice for larger tasks. It stays in the context together with a note that the user has not seen it. Without that, the model answered "Die Fristen wurden korrigiert" **[M]**. What remains is added to the answer, so that it is also spoken.
- Traces are kept in memory for the last 20 answers (`GET /api/traces`), and not at all if the answer knows something sensitive. Deleting a conversation deletes its traces.

**Implemented: plan, execute, review** (`orchestrator/agenda.py`). The goals of a plan become an `Agenda`, which the program keeps and the model only proposes changes to.

- `outcome` classifies each step from its state, code and result. After each round, the model gets these outcomes and returns an `Assessment` as JSON: changed goals, the next goal and the way there (2 to 4 s **[M]**). If it is unusable, the agenda goes on without it. A goal cannot become done without a successful step.
- The state of the agenda follows at the end of the context, so that the cached prefix stays the same.
- Budgets: 3 failed rounds or 12 rounds per goal, 40 rounds per task, 3 nudges if the model answers with open goals. `_repeats` blocks a call that failed twice with the same arguments, and the third identical reading without a change in between (`RETRY_LIMIT`), and names another tool. This applies to all requests, planned or not.
- `_read_back` reads a written file through the same preparation and policy as any other call, but only if that needs no approval. Until then, its goal cannot count as done, and the answer gets "Nicht bestätigt: …".
- If less than 3,500 tokens are free, the model notes what it still needs, and older results are shortened in the context. The stored steps and the evidence keep the full text.
- After `[OVERRIDE_DETECTED]`, the rest of the round is skipped, and the model answers without tools. "Weiter" takes the agenda of the session up again, with renewed budgets. In a test with the real model, no file was read twice **[M]**. The agenda is dropped by another question, by deletion of the conversation, and if the answer knows something sensitive.
- `agent` in `input.text` (the switch *Agent*) forces a plan for one request, and so do phrases such as "Arbeite agentisch" in `needs_plan`. If the plan is unusable then, the request itself becomes the only goal.
- The agenda grants nothing: every call still passes the policy.

### 8.3 Task lifecycle

```mermaid
stateDiagram-v2
    [*] --> RECEIVED
    RECEIVED --> RUNNING
    RECEIVED --> PLANNING: workflow
    PLANNING --> WAITING_APPROVAL: plan shown
    RUNNING --> WAITING_APPROVAL: risky call
    WAITING_APPROVAL --> RUNNING: approved or denied
    WAITING_APPROVAL --> EXPIRED: timeout
    RUNNING --> PAUSED: preempted or restart
    PAUSED --> RUNNING
    RUNNING --> COMPLETED
    RUNNING --> PARTIAL: some steps failed
    RUNNING --> FAILED
    RECEIVED --> CANCELLED
    PLANNING --> CANCELLED
    WAITING_APPROVAL --> CANCELLED
    RUNNING --> CANCELLED
    PAUSED --> CANCELLED
    COMPLETED --> [*]
    PARTIAL --> [*]
    FAILED --> [*]
    CANCELLED --> [*]
    EXPIRED --> [*]
```

A denial returns to `RUNNING`, because the model should be able to explain or choose another way. The same call with identical arguments is then blocked for the rest of the task.

**Agent loop** (pseudocode, about 200 lines when implemented):

```text
while steps < limit and tokens < budget and not cancelled:
    stream model output, forward text deltas
    if no tool calls: finish
    for call in tool calls (sequential by default; read-only calls may run in parallel):
        validate arguments          -> on error: feed back, max 2 repairs
        reject repeated identical failing call
        decision = policy.authorize(call)
        ask / deny / execute
        store result; put a truncated form in context, full output in an artifact
on limit reached: summarise state, report honestly what is unfinished
```

Starting limits **[E]**: 8 steps for a conversational turn, 25 per workflow step, 2 plan revisions, a wall-clock limit per task. All are configuration.

### 8.4 Architecture styles compared

| Style | Strength | Weakness here | Use |
|---|---|---|---|
| Single agent | One context, easy to debug, cache-friendly | Tool list and context grow | **Phases 1–4** |
| Multi-agent (peers) | Separate perspectives, parallelism with enough compute | One GPU serialises them; messages lose information; errors multiply | Not planned |
| Hierarchical | Parent delegates a bounded job with a *clean context* | Needs a good task description | **Phase 5**, for research and coding |
| Event-driven | Reacts without a user request | Harder to reason about | **Phase 6**, only as a *trigger* for the same runtime |

The benefit of a sub-agent in this system is **context isolation, not parallelism**: a research profile reads twenty pages and returns one page of findings.

### 8.5 Framework choice

**Recommendation: write the agent loop yourself; do not adopt LangGraph or Pydantic AI at first.** The loop is small, while its difficult parts (permission decisions, taint, cancellation that stops the GPU, approvals across clients) are specific to this system and would have to be fitted into a framework's lifecycle.

Both frameworks are actively released (LangGraph 1.3.6 and Pydantic AI 2.84.0 in December 2026) and support human approval **[S]**. If the Phase 5 workflow runner grows beyond sequential steps, checkpoints and simple dependencies, evaluate LangGraph for *that component only*, behind the same port.

## 9. Memory and knowledge architecture

### 9.1 Memory types

| Type | Content | Storage | Indexed by | Lifetime |
|---|---|---|---|---|
| **A. Working** | Current messages, task state, active artifacts | Process memory, persisted in `messages`, `tasks` | Session, sequence | Session; compacted into summaries |
| **B. Episodic** | Past conversations, tasks, outcomes | `messages`, `episodes` (summary per closed session) | Time, FTS5, vector | Raw text by retention setting; summaries longer |
| **C. Semantic** | Facts, preferences, projects, relations | `facts`, `entities`, `relations` | Entity, predicate, FTS5, vector | Until superseded, expired or deleted |
| **D. Procedural** | Proven procedures, reusable instructions | `procedures` (versioned Markdown + tool list) | Goal embedding, success count | Until replaced; created only with approval |
| **E. External** | Documents, notes, saved pages | `documents`, `chunks`, blobs | Path, hash, FTS5, vector, metadata | Follows the source file |

### 9.2 Storage decision

| Option | Assessment |
|---|---|
| **SQLite + FTS5 + sqlite-vec** | **Chosen.** One file, one transaction, one backup. Deleting a memory removes text, index and vector atomically |
| PostgreSQL + pgvector | Best next step if several machines or heavy concurrent writes appear |
| Qdrant | Strong filtering and scaling, but a second store to keep consistent. Reconsider beyond roughly 500,000 chunks **[E]** |
| ChromaDB, FAISS | Chroma adds little over SQLite here; FAISS is a library without persistence, metadata or deletion semantics comparable to a database |
| Redis | No shared cache is needed in a single process |
| Graph database | Two tables (`entities`, `relations`) and recursive SQL cover one- or two-hop questions |

**Known risk:** `sqlite-vec` is a small project. The stable release is 0.1.9 (March 2026) and approximate-nearest-neighbour indexes exist only in alpha releases **[S]**. Exact search scales linearly: 43 ms at 50,000 vectors **[M]** implies roughly 0.4 s at 500,000 **[E]**. Vectors are derived data and can be rebuilt from text, so replacing the index is a contained change behind the `VectorIndex` port.

```mermaid
erDiagram
    SESSION ||--o{ MESSAGE : contains
    SESSION ||--o| EPISODE : "summarised as"
    TASK ||--o{ TASK_STEP : has
    TASK_STEP ||--o{ TOOL_CALL : makes
    TOOL_CALL ||--o{ APPROVAL : "may need"
    ENTITY ||--o{ FACT : "subject of"
    ENTITY ||--o{ RELATION : from
    FACT ||--o{ FACT_SOURCE : "supported by"
    FACT |o--o| FACT : supersedes
    MESSAGE ||--o{ FACT_SOURCE : evidences
    DOCUMENT ||--o{ CHUNK : "split into"
    CHUNK ||--o{ FACT_SOURCE : evidences
```

### 9.3 Write path: what is worth remembering

```mermaid
flowchart TD
    A["Session idle or closed"] --> B["Extract candidate facts (background, JSON schema)"]
    B --> C{"Source is trusted?"}
    C -->|"web, mail, tool output"| D["Store only as document knowledge, never as user fact"]
    C -->|"user statement"| E{"Passes the filter?"}
    E -->|no| X["Discard"]
    E -->|yes| F["Find similar facts: same entity + predicate, or close vector"]
    F --> G{"Relation to existing"}
    G -->|same| H["Add source, raise confidence"]
    G -->|contradicts| I["Close old fact (valid_to), link new one"]
    G -->|new| J["Insert"]
    H & I & J --> K{"Sensitive or inferred?"}
    K -->|yes| L["Pending: ask the user"]
    K -->|no| M["Active"]
```

A candidate passes the filter only if it is **durable** (likely still true next month), **useful** (would change a future answer), **attributable** (points to a specific message) and **not a secret**. Credentials are removed by pattern and entropy checks *before* extraction.

| Safeguard | Mechanism |
|---|---|
| Wrong information | The assistant's own statements are never evidence. Inferences stay `pending` until confirmed |
| Outdated information | `valid_from` / `valid_to`, superseding instead of overwriting, an optional `expires_at`, type-specific review dates |
| Confidence | Explicit statement 0.95, repeated observation 0.8, single inference 0.5 as starting values **[E]**. Below 0.6 a fact is phrased as uncertain or not used |
| Duplicates | Exact: normalised hash. Semantic: vector candidates, then an equality check by the model |
| Consolidation | Nightly job: merge duplicates, summarise old episodes, list conflicts for review |
| Forgetting | `forget` deletes the fact, its vector, its FTS entry and derived summaries. The audit log keeps an ID, not the content |

"Remember that ..." bypasses extraction and writes directly. You can always list, edit and delete everything that is stored.

**Implemented so far** (`cgd/tools/memory.py`, `cgd/policy/memory.py`, `facts` table): only explicit remembering and forgetting. It is simpler than the design above in these points:

- A fact is one short sentence without entity, predicate or confidence. Its source is the turn it comes from, or "entered by hand". Changing a fact adds a new row that replaces the old one; deleting it deletes the replaced versions as well.
- All facts are given to the model at the beginning of every conversation, as a message before the summary, not in the system prompt. They are limited to 9,000 bytes instead of being searched. A changed fact therefore costs one cold prompt in an open conversation.
- `remember` runs without approval only if a pattern finds the request in the current message. In all other cases it asks. `forget` always asks. The text to be deleted appears only in that request and not in the `tool_calls` table.
- A search query may contain words from the memory. An earlier version asked in this case, also for harmless words such as the place of residence.
- The model sometimes claimed to have deleted something without calling the tool. The orchestrator therefore compares the request and the answer with the calls that were made, and adds a notice.
- The original statement stays in its conversation, and in the summary of that conversation, until the conversation is deleted.

### 9.4 Read path

1. **Filter first** by metadata: type, project, time range, status `active`.
2. **Search twice:** FTS5 (names, error codes, exact words) and vectors (meaning), 20–30 candidates each.
3. **Fuse** with Reciprocal Rank Fusion, `score = Σ 1 / (60 + rank)`. It needs no calibration between unlike scores.
4. **Adjust** mildly for recency and confidence.
5. **Rerank (optional).** Add `Qwen3-Reranker-0.6B` only if the retrieval test set shows a real gain, since it costs latency.
6. **Pack** into the token budget with source, date and confidence.

**Embeddings.** `Qwen3-Embedding-0.6B` (Apache 2.0) in a separate worker. A query takes 12 ms on the GPU and 101 ms on the CPU; bulk indexing reaches 187 chunks/s on the GPU against 1.7 on the CPU, at 502 tokens per chunk **[M]**. Therefore: **queries on the CPU, bulk indexing on the GPU** while voice is inactive, because the worker needs about 1.8 GB (section 13.2). Do not serve embeddings through Ollama with the settings in 13.6: with one permitted model, each request would displace the LLM. `BGE-M3` (MIT) is the alternative; compare both on 50 of your own German and English queries before indexing at scale. Store the model name with each vector: changing the model requires a complete re-index.

**Implemented so far** (`cgd/tools/recall.py`, `cgd/tools/library.py`, `cgd/llm/embedding.py`, tables `documents`, `passages` and `passage_words`): search in past conversations and in documents. It deliberately differs from the design above and below in these points:

- The model asks for a search with the tools `search_conversations` and `search_documents`; nothing is retrieved before it has seen the question. The results are marked as private data. They stay in the prompt like every tool result, so the cached beginning does not change.
- `multilingual-e5-small` (MIT, 8 bits, 118 MB) with ONNX Runtime on four CPU threads replaces Qwen3-Embedding. It needs no GPU memory and no worker process: about 75 passages/s, 2 ms for a query **[M]**. With 12 German and English cases, `multilingual-e5-base` was no better and half as fast **[M]**. A German question missed an English document among 150 similar German ones **[M]**.
- Vectors are plain columns with 16-bit numbers, compared exactly with NumPy. `sqlite-vec` is not needed for at most 50,000 passages of documents.
- FTS5 uses the trigram tokenizer, which finds parts of German compound words. Its `secure-delete` option and `secure_delete` of SQLite remove deleted words from the file.
- There is no threshold: the likeness of fitting passages (from 0.77) and of unrelated ones (up to 0.80) overlaps **[M]**. The result tells the model that nothing may fit, and it has to judge.
- **Search in the sidebar** (`cgd/tools/chat_search.py`, `GET /api/search`) is for the user, so nobody judges afterwards whether a hit fits, and it needs a threshold. `Embedder.fitting` first subtracts the mean of 20 everyday questions from both vectors, which separates fitting from unrelated chats independently of their number: 26 of 30 descriptions found, 2 of 20 false ones **[M]**. Literally, every term has to occur somewhere in the chat; terms under three letters and parts of the labels "Frage" and "Antwort" are searched without the index. Both rankings are fused with the literal one counted twice. The page asks for literal hits after 180 ms and for both 180 ms later. With 2,000 chats, a search takes 0.05 to 0.2 s **[M]**.
- **Titles and pins** are the columns `title` and `pinned_at` of `sessions`. `title_is_custom` and `is_pinned` follow from whether they are empty, so they cannot contradict them; the service reports all four. The automatic title is not stored, it is always the first question. `SqliteStore.sessions` keeps its order by last use, as the terminal client resumes the first one; only the page groups. In the search, titles of the user get vectors of their own, kept in memory, and count 1.25 times.
- **Sections, projects and the archive** are the table `groups` and the columns `section_id`, `project_id`, `is_unread` and `is_archived` of `sessions`. `PATCH /api/sessions/{id}` changes only what the request contains.
- **Undoing a deletion** (`cgd/api/trash.py`). `POST /api/sessions/{id}/trash` sets `deleted_at`, which hides the conversation from the list, the search and the tools of the model, and starts a timer of 12 s for the real deletion. `DELETE` on the same address stops it. Closing the service deletes what is waiting, and the next start does so after a crash.
- Only the first line of a result of `search_conversations` is saved, so that deleting a conversation deletes it everywhere, except for what a later answer quotes.
- Changed files are recognised by time and size. A low-priority thread does the indexing. Passages have at most 1,000 characters, end at pages, headings, lines or sentences, and do not overlap.
- Recency, confidence, reranking, summaries per conversation and an evaluation set are still missing.

**Chunking.** By structure, not fixed length: headings and paragraphs, about 400–600 tokens, with the heading path prefixed. Tables remain intact and repeat their header row. Code splits by function or class. Conversations split by exchange. Only non-structured text gets a 10–15 % overlap.

**Ingestion.** Watched folder → content hash → parse → chunk → embed → swap in one transaction. An unchanged hash does nothing; a deleted file removes its chunks.

### 9.5 Context construction

Ordering matters more than any other detail here, because Ollama reuses the unchanged beginning of a prompt:

| Position | Block | Budget of 32k **[E]** | Changes |
|---|---|---|---|
| 1 | Persona, rules | 1,000 | Rarely |
| 2 | Tool schemas, fixed order | 3,000 | Per profile |
| 3 | Core user profile | 500 | Daily |
| 4 | Summary of older conversation | 1,500 | On compaction |
| 5 | Recent messages, tool results | 14,000 | Append only |
| 6 | Retrieved memory, time, active window | 4,000 | Every turn, placed with the newest user message |
| – | Reserved for the answer | 8,000 | – |

Never put the current time or retrieved memories in the system prompt: that invalidates everything after them. Compaction runs when the session is idle, since it forces one cold prompt. Above about 16,000 estimated tokens, older turns are summarised until about 6,000 remain; the complete text stays in the database and in the user interface.

## 10. Audio and real-time voice

### 10.1 Pipeline

```mermaid
flowchart LR
    subgraph In["Input"]
        A["PipeWire source with echo cancellation"] --> B["16 kHz mono ring buffer"]
        B --> C["Wake word"]
        B --> D["Silero VAD"]
        C --> E["Turn manager"]
        D --> E
        E --> F["Whisper turbo"]
    end
    F --> G["Daemon"]
    subgraph Out["Output"]
        G --> H["Sentence segmenter + text normaliser"]
        H --> I["TTS queue"] --> J["Playback"]
    end
    D -->|speech during playback| K["Barge-in"] --> J
    K --> G
```

| Stage | Choice | Rationale |
|---|---|---|
| Capture | `sounddevice` on PipeWire | Selects devices by name, handles hot-plugging through reconnect |
| Echo cancellation | Built into Chromium (WebRTC), used by the page; PipeWire `module-echo-cancel` for a separate voice client | **Essential for barge-in on loudspeakers**; otherwise the assistant interrupts itself. A headset avoids the problem |
| Noise reduction | None beyond WebRTC at first | Aggressive denoising can reduce STT accuracy |
| VAD | Silero VAD 6.3 | Small, runs on the CPU |
| Wake word | Silero VAD and Whisper; LiveKit WakeWord 2.x remains an option | No ready-made model exists for "CGD"; see below |
| STT | `faster-whisper`, `large-v3-turbo`, `int8_float16`, GPU | See 10.2 |
| TTS | `Qwen3-TTS-0.6B-CustomVoice` on the GPU; Piper `de_DE-thorsten-high` on the CPU as fallback | First sound after 0.09–0.15 s, streaming, about 3.0 GB VRAM **[M]**. Piper needs 0.22–0.50 s per complete sentence on the CPU **[M]** |
| Speaker identification | Future | A convenience filter; **never** an authentication factor, since voices can be cloned |

**Implemented so far** (`cgd/speech/listening.py`, `web/listener.js`): the page keeps the microphone open and sends 0.3 s pieces over `/api/listen`. Silero VAD finds phrases on the CPU, and Whisper recognises each phrase after a pause of 0.8 s. A phrase counts as a call if it begins with the name, or with a greeting and words that sound like the name. The question ends after 2 s of silence (`question_pause_s`); what is said before that is appended.

- **Why not a wake word model:** there is none for "CGD", and training one needs the external service described below. Whisper is already loaded, so this costs no additional VRAM. The price is that every phrase in the room is transcribed, up to three times, at about 0.1 s of GPU time each **[M]**, and forgotten.
- **Accuracy [M], five artificial voices:** 105 of 120 calls with eight different greetings worked, from 15 of 15 for Hi, Na and Guten Morgen to 8 of 15 for Moin; Hey reached 14. The name without a greeting worked in 12 of 15, and with a pause of 2.5 s after the name in 11 of 15. Results vary by two or three between runs, because the voices do. Of 120 similar sentences, three triggered it, such as "Hallo Siggi, was gibt es?". Real voices, background noise and hours of television are untested.
- **Three attempts:** Whisper first listens without a hint, which keeps "CDU" or "KGB" from becoming "CGD". If it does not find the name and no other abbreviation comes first, it gets the hint "Hi CGD, hey CGD, hallo CGD.", and then a second one. A hint with only "Hallo CGD." made it leave out the name after "Hey" and "Hi" in most cases.
- **Safety:** anybody in the room, or a video, can call the assistant. A call has the same rights as typed text and no more: what it may approve is limited, see below.
- **Interrupting:** listening continues while the assistant works or speaks. The echo cancellation of Chromium, which the app window uses as well, removes the assistant's own voice: with the loudspeaker signal fed into the microphone at full level, nothing of it was left **[M]**. Its voice is lowered while somebody else speaks, because a call at the same volume is otherwise distorted (13 instead of 8 of 16 calls understood **[M]**). A call silences it at once; "stopp" cancels the answer, and a question replaces it.
- **"Stopp" while busy:** short phrases are recognised once more with hints that contain "CGD, stopp". In 40 other sentences this invented no call. In a virtual sound system, 11 of 12 calls stopped the voice in the browser and 7 of 7 in the app window, 1.0–1.4 s after the last word **[M]**. Real rooms and loudspeakers are untested, and so is the echo cancellation of Firefox.
- **Approvals by voice** (`domain/approvals.py`): the answer may have several sentences, up to 30 words. Fixed phrases such as "du hast meine Erlaubnis" are recognised as a whole, because the same words in another order can be a question. Every other word has to be on a short list, so one foreign word makes the answer unclear, and the request stays open. The page sends the text together with the id of the request that was visible when speech began (`approval.say`); the service decides. Critical actions (`Decision.is_critical`, set by the policy) need a click, or the switch in the settings and an explicit permission, such as "erlauben" or "du darfst das". Passwords and plugins always need a click. While a request is open, the listener lets a single "ja" through, but not if the assistant is saying the same words. A second attempt with a hint, because "Abbrechen" is heard as "Erbrechen", can only refuse. A request older than `voice_approval_s` (5 minutes) can only be permitted with a click. Within the conversation mode, no name is needed.

**Wake word caveat.** The LiveKit trainer generates its speech samples through LiveKit's hosted inference service **[S]**. Only the phrase is involved, not your recordings, but it is an external account. Detection then runs locally. The published accuracy (89 % against 46 % for openWakeWord at 0.5 false alarms per hour) is the vendor's own benchmark for one English phrase **[S]**.

### 10.2 Speech recognition: test result

Three synthetic German sentences, partly with English technical terms, while `qwen3.5:27b` was loaded **[M]**:

| Engine | Time per sentence | VRAM | Observation |
|---|---|---|---|
| **Whisper large-v3-turbo, GPU** | 60–82 ms | 1.3 GB | One technical term and one word misheard |
| Whisper large-v3-turbo, CPU | 2.2–2.4 s | 0 | Same text; too slow for dialogue |
| Parakeet TDT 0.6B v3 int8, CPU | 124–171 ms | 0 | More errors on the mixed sentence, and it changed an imperative into a statement |

**Choice: Whisper turbo on the GPU, Parakeet on the CPU as fallback** when VRAM is needed. The sample is tiny and synthetic, and some errors came from the test voice: when Qwen3-TTS spoke the mixed sentence, Whisper recognised the technical term that it had missed with Piper **[M]**. Phase 3 begins with a recording of about 50 of your own commands.

**Implemented so far** (`cgd/speech/`, `web/recorder.js`): push-to-talk in the page, so it works in the app and in the browser without a separate voice client. The page records, converts to 16 kHz and sends the recording when it ends; the text goes into the input field. Measured beside the loaded LLM **[M]**: 50–150 ms per sentence, 1.2–1.3 GB VRAM, 2.0 s to load the model, which happens while the user is speaking.

**Long recordings must be divided.** Given 264–322 s of varied sentences at once, Whisper turbo silently left out up to about a third of them, with every setting tried. Divided at pauses with Silero VAD into single phrases, all sentences arrived, in about 3.7 s **[M]**. Preferred words (`hotwords`) did not help and made recognition slightly worse.

**Known dependency problem:** `faster-whisper` 1.2.1 (last released October 2025) fails with PyAV 19.1 when it opens a file **[M]**. Passing a NumPy array avoids the faulty path, and that is what a microphone pipeline does anyway. Pin `av` regardless.

### 10.3 Latency budget

From the end of speech to the first sound:

| Step | Time | Basis |
|---|---|---|
| Silence needed to detect end of turn | 500 ms | [E], tunable |
| Transcription | 60–80 ms | [M] |
| Recall and context | 50–100 ms | [E] |
| First token, warm prefix | 110–200 ms | [M] |
| First sentence, about 15 tokens | 310 ms | [M] derived from 48 tokens/s |
| First sound from Qwen3-TTS | 90–150 ms | [M], without simultaneous LLM load |
| Playback buffer | 50 ms | [E] |
| **Total** | **about 1.2–1.4 s** | |

The largest item is waiting for silence, not the GPU. Improvements in order of value:

1. Keep the model resident and the prefix warm. A cold model costs 4–6 s to load **[M]**.
2. Start with a short clause: emit the first segment at a comma once it exceeds about 40 characters.
3. Transcribe speculatively after 200 ms of silence; discard the result if speech resumes.
4. Replace fixed silence with a semantic end-of-turn model.
5. For tool calls, say a brief acknowledgement immediately ("I'll check").

### 10.4 Turn-taking and barge-in

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> LISTENING: wake word or hotkey
    LISTENING --> TRANSCRIBING: end of turn
    LISTENING --> IDLE: no speech
    TRANSCRIBING --> THINKING: valid text
    TRANSCRIBING --> LISTENING: empty
    THINKING --> SPEAKING: first audio
    THINKING --> LISTENING: user speaks again
    SPEAKING --> LISTENING: barge-in
    SPEAKING --> FOLLOW_UP: finished
    FOLLOW_UP --> LISTENING: speech within 6 s
    FOLLOW_UP --> IDLE: timeout
```

On detected speech during playback, lower the volume at once. Stop only after about 250 ms of confirmed speech, so that a cough or "mhm" does not end the answer. Then flush the buffer, cancel the task and tell the daemon how much was actually heard. The history stores only that part. **A barge-in cancels speech and generation, but never a tool call already in progress**: that call finishes or is explicitly cancelled.

### 10.5 Cascade versus native speech-to-speech

| | STT → LLM → TTS | Native speech-to-speech |
|---|---|---|
| Latency | About 1.3 s here | Can be much lower; full duplex |
| Prosody and emotion | Lost in transcription | Preserved |
| Tool use and permissions | Fully inspectable text | Rare and less mature |
| Model choice | Any LLM | Bound to the speech model |
| VRAM | About 4.2 GB extra for STT and TTS | Would compete with or replace the 27B model |
| German | Good | Not confirmed for the open models found (PersonaPlex, Nemotron VoiceChat) **[S]** |

**Recommendation: cascade.** Revisit when an open model offers German, reliable tool calling and a footprint that fits beside the main model.

**Speech synthesis choice.** `Qwen3-TTS` (Apache 2.0) supports German and runs at about four times real time beside the loaded LLM **[M]**. Whisper transcribed three of four test sentences perfectly and misheard only "pytest", which indicates intelligibility but says nothing about how pleasant the voice is: listen before deciding. Three constraints apply:

- Streaming comes from the community package `faster-qwen3-tts`, not from the official one **[S]**.
- It failed with `transformers` 5.24.1 and worked with 5.15.1 **[M]**. Pin that version in the voice client's own environment.
- The first call takes about 1.7 s **[M]**, so synthesise one phrase at start-up.

Kokoro does not list German, and Voxtral-TTS is limited to non-commercial use **[S]**.

**Implemented so far** (`cgd/speech/synthesis.py`, `cgd/speech/reading.py`, `web/speaker.js`): Piper with `thorsten-high` on the CPU, although Qwen3-TTS sounds more natural. Beside the LLM and Whisper, Qwen3-TTS would leave only about 880 MiB of VRAM, and Piper is fast enough: 0.2–0.5 s per sentence, and first sound 0.8 s after the first text of an answer **[M]**, most of which is the time in which the first sentence is written. `SpeechSynthesizer` is the only place that knows the engine, so Qwen3-TTS can be added later.

- The page divides the streamed Markdown into sentences and plays them in order through Web Audio, with at most three parts prepared ahead. This works in the app and the browser without a separate voice client.
- Numbers, dates, units and abbreviations are rewritten before they are spoken. The rules come from a round trip in which Whisper listens to Piper: "28. Dezember" was split at the full stop, and 1234 was understood in only 10 of 20 attempts as digits, but in 20 of 20 as words **[M]**.
- **Several languages** (`speech/languages.py`, `speech/voices.py`): Piper has no `<lang>` tag, so a text is divided by language, each part is spoken by the voice of its language, and the parts are joined to one WAV. Silence at the joints is cut to 40 ms, the loudness is made equal, and a part inside a sentence gets a comma, so that the voice does not fall. The page needs no change.
  - Each sentence first gets a main language, and then single words are compared by their frequency in both languages (`wordfreq`). A word switches only if it is at least ten times as frequent in the other language. Words that are common in both never switch, and short lists correct the rest: German words that look English ("Gift", "Hut") and loanwords that the German voice says wrongly ("Cache", "Plugin").
  - In 30,000 German sentences from Tatoeba, about 85 parts switched, nearly all of them English terms or foreign names, and 4 sentences were taken for English. In 24 mixed sentences with 38 English terms, Whisper understood 75–82 % of the terms, and 46 % with the German voice alone; pure English sentences had 0–3 % and 40 % word errors **[M]**. Whisper is only a substitute for a listener.
  - An utterance takes about 0.15 s on the CPU, and loading both voices 0.65 s once **[M]**.
- Only the window that sent the question speaks. A recording with *Sprechen* silences the voice.

**Conversation mode** (`web/stage.js`): only another presentation of the same page, switched by a class on `body`. The chat goes on behind it and is saved as usual; `style.css` hides everything except the status, the way back, requests for approval and problems.

The page sends `direct` over `/api/listen`, after which `NameListener` accepts every phrase as a question, also without the name, and ends it after `conversation_pause_s` (1.3 s) instead of `question_pause_s`. The chat keeps its rule: without the name, nothing happens.

Interrupting needs no name either (`speech/conversation.py`):

- **Pausing first:** after 0.5 s of speech, the page pauses the voice, for at most 3 s, and continues at the same place if it was nothing. This also makes the sentence understandable: with the voice only lowered, "Nein, erzähl mir lieber in zwei Sätzen etwas über Italien" became "Seine Lieber in 2000 über Italien" **[M]**.
- **Noise:** Whisper also finds words in coughing and laughing, such as "Vielen Dank.". Its confidence, the number of words and the speed of speaking tell them apart. Hesitation and signs of listening, such as "ja, genau", do not interrupt.
- **Its own voice:** the page sends every part before it is spoken (`say:`), and a phrase that mostly repeats it is ignored.
- **Unfinished questions:** if the user goes on before anything of the answer was heard, the new part is added to the question.
- **No hint for "Warte mal":** a hint for Whisper raised the recognised stop words from 25 to 31 of 49, but also turned 15 of 110 recorded noises into "Warte mal!" **[M]**. Without it, short stop words are missed more often, above all while the assistant speaks.

The glow follows the loudness that an `AnalyserNode` measures in `speaker.js`, and pulses while the model works. The chosen face is stored by the service in `preferences.json`, because the app window keeps nothing between starts.

## 11. Multimodal perception

**Principle: perceive on demand.** Continuous screen or camera analysis would occupy the GPU and record private data without need.

```mermaid
flowchart LR
    A["Screenshot, image, PDF, video"] --> B["Store original as artifact"]
    B --> C{"Text available without vision?"}
    C -->|yes| D["Parser / accessibility tree"]
    C -->|no| E["Downscale or crop"] --> F["qwen3.5 vision"]
    D --> G["Observation: text, structure, provenance, confidence"]
    F --> G
    G --> H["Context, marked untrusted"]
```

| Input | Method | Limit |
|---|---|---|
| Images, visual questions | `qwen3.5:27b` directly | About 2.9 s for a trivial question at 1280×720 or 2560×1440 **[M]** |
| OCR | Same model for occasional images; Docling's OCR for bulk | The model may invent illegible text; keep the original |
| Object detection | None at first; a small detector only for a real camera use case | Vision LLMs are imprecise at coordinates |
| Screenshot | XDG Desktop Portal | GNOME may ask for consent |
| Active window | Small GNOME Shell extension exposing title and app ID over D-Bus | Wayland offers no general API; must be updated with GNOME versions |
| UI elements | AT-SPI accessibility tree before pixels | Coverage differs by application |
| PDF, tables | Docling (local) | Scans need OCR and are slow |
| Video | `ffmpeg` scene-change frames, at most about 16, plus transcript | No true temporal understanding |
| Live camera | Motion detection on the CPU, then single frames | Continuous inference is not feasible beside dialogue |

**Token cost.** A 2560×1440 screenshot costs about 3,600 tokens, a 1280×720 image about 900 **[M]**. Crop to the active window first, and after the answer replace the image in the history with its textual description.

**Structured result.** Each observation contains `kind`, `text`, optional `elements` (role, label, bounds), `artifact_id`, `source`, `captured_at` and `trust="untrusted"`. Text visible on the screen is data, not an instruction.

## 12. Technology stack

Versions are the current PyPI releases on 2026-12-28 **[S]**. Commit the `uv.lock` file; upgrade deliberately.

### 12.1 Selected

| Layer | Technology | Responsibility | Why it fits | Drawback | Alternative | Hardware | Effort | When |
|---|---|---|---|---|---|---|---|---|
| Runtime | Python 3.13 via `uv` | Language, environments | Broad wheel support; independent of the system's Python 3.15 | A second interpreter | 3.14 | – | Low | Phase 1 |
| LLM server | Ollama 0.40 | Inference, loading, caching | Already installed; native tools, vision, JSON schema | Less control than raw llama.cpp | llama.cpp server, vLLM | 19 GB VRAM | Low | Phase 1 |
| Main model | `qwen3.5:27b` Q4_K_M | Chat, reasoning, tools, vision | One model for all; Apache 2.0 | Slow thinking mode | `qwen3.8:27b` family | 19 GB VRAM | Low | Phase 1 |
| API | FastAPI 0.169 | WebSocket, REST | Typed, asynchronous, familiar | – | Litestar | Minimal | Low | Phase 1 |
| Schemas | Pydantic 2.14, pydantic-settings | Validation, configuration, tool schemas | One definition for all three | – | msgspec | Minimal | Low | Phase 1 |
| Storage | SQLite (WAL), SQLAlchemy Core 2.1, Alembic | All state | No server, simple backup | One writer at a time | PostgreSQL | Disk | Low | Phase 1 |
| Logging | stdlib `logging` | JSON logs | No dependency | Context by hand | structlog | Minimal | Low | Phase 1 |
| Sandbox | bubblewrap + `systemd-run --user` | Isolation, resource limits | Installed; no daemon | Profiles need care | Podman | Minimal | Medium | Phase 2 |
| Web reading | httpx, trafilatura | Fetch, extract | No browser needed for most pages | No JavaScript | Playwright | Minimal | Low | Phase 2 |
| Search | SearXNG (self-hosted) behind a port | Web search | No API key | Engines may block it | A paid search API | Container | Medium | Phase 2 |
| Secrets | GNOME Keyring via `keyring` | Tokens | Encrypted at login | Needs an unlocked session | systemd credentials | – | Low | Phase 2 |
| STT | faster-whisper turbo | Transcription | 60–80 ms **[M]** | Quiet upstream project | Parakeet via `onnx-asr` | 1.3 GB VRAM | Medium | Phase 3 |
| TTS | Qwen3-TTS 0.6B via `faster-qwen3-tts`; Piper 1.9 as fallback | Speech | First sound in 0.09–0.15 s **[M]**, German, Apache 2.0 | Community package, strict version pin | Piper alone | 3.0 GB VRAM | Medium | Phase 3 |
| VAD | Silero | Speech detection | Small | – | WebRTC VAD | CPU | Low | Phase 3 |
| Wake word | Silero VAD and Whisper | Activation | No training, no additional VRAM | Transcribes every phrase in the room | LiveKit WakeWord 2 | GPU, briefly | Medium | Phase 3 |
| Vectors | sqlite-vec 0.1.9 | Semantic search | Same file and transaction | Exact search only | Qdrant | CPU | Low | Phase 4 |
| Embeddings | Qwen3-Embedding-0.6B, sentence-transformers | Vectors | Multilingual, open, 187 chunks/s **[M]** | Shares the GPU with TTS | BGE-M3 | 1.8 GB VRAM for bulk work, CPU for queries | Low | Phase 4 |
| Documents | Docling | PDF, tables | Local, structured | Heavy dependencies; run in a separate environment | pypdf | CPU or GPU | Medium | Phase 4 |
| Integrations | MCP SDK 2.x | Third-party tools | Standard | Quality of servers varies | Native tool | Minimal | Medium | Phase 5 |
| Browser | Playwright | Interactive sites | Robust, own profile | Fragile per site | browser-use | 1 GB RAM | High | Phase 5 |
| Smart home | Home Assistant | Devices | One integration instead of dozens | A separate system | MQTT directly | Any small host | Medium | Phase 8 |

Piper's GPL-3.0 licence is irrelevant for private use, and Piper is now a dependency of CGD. The recordings behind the voice `thorsten-high` are CC0, but the model was fine-tuned from the English voice `lessac` **[S]**, whose terms have not been checked. The English voice `john` was trained on public domain recordings from LibriVox, but fine-tuned from the voice `kristin`, whose origin has not been checked. The data of `wordfreq` is CC BY-SA 4.0. If you intend to distribute CGD under another licence, clarify this first, or keep the TTS engine as a separately installed process.

### 12.2 Considered and not selected

| Technology | Reason |
|---|---|
| LiteLLM | Solves many providers; one local model and one optional cloud adapter are about 150 lines |
| LangGraph, Pydantic AI | See [8.5](#85-framework-choice) |
| LlamaIndex, Haystack | Retrieval here is two queries and a fusion formula; owning it makes it testable |
| vLLM | Excels at many concurrent requests. For one user it offers little, and version 0.36 needs Python below 3.15 |
| Transformers / PyTorch in the daemon | PyTorch lives only in the voice client and the embedding worker. The daemon stays small and free of CUDA version conflicts |
| Redis, Celery, RabbitMQ, NATS, Temporal | See [6.1](#61-mechanism-per-boundary) |
| Docker for the daemon | It needs D-Bus, keyring, files and audio. Use a systemd user service; containers are right for SearXNG |

## 13. LLM deployment and GPU strategy

### 13.1 Measured behaviour of `qwen3.5:27b`

| Context | Total VRAM in use | Generation | First token, warm |
|---|---|---|---|
| 8k | 17.7 GB | 48.4 tokens/s | 0.12 s |
| 16k | 18.1 GB | 48.4 tokens/s | 0.11 s |
| **32k** | **19.1 GB** | **48.6 tokens/s** | **0.11 s** |
| 32k, filled with 22.8k tokens | 19.1 GB | 44.8 tokens/s | 0.20 s (cold: 7.5 s) |
| 64k | 21.2 GB | 48.1 tokens/s | 0.11 s |

All **[M]**, thinking off, decimal rounding of MiB values, always 100 % on the GPU. The desktop runs on the integrated AMD graphics, so nearly all 24,564 MiB are available.

### 13.2 VRAM budget

| Component | MiB | Basis |
|---|---|---|
| `qwen3.5:27b`, 32k context | 19,094 | [M] |
| Extra after image input | 350 | [M] |
| Whisper turbo | 1,268 | [M] |
| Qwen3-TTS 0.6B | 2,974 | [M] |
| **Sum** | **23,686 of 24,564** | Each part measured beside the LLM; the sum is calculated |
| **Free** | **about 880** | Tight, so other GPU applications matter |

The GPU is therefore used fully, but by mode:

| Mode | On the GPU | Total |
|---|---|---|
| **Conversation** (default) | LLM 32k + Whisper + Qwen3-TTS | 23.7 GB |
| **Indexing** (voice inactive) | LLM 32k + embedding worker | about 21.2 GB |
| **GPU shared** with a game or training job | Unload the LLM on request; text-only administration remains | – |

VAD, wake word and query embeddings stay on the CPU: they are fast enough there, and moving them would only consume scarce memory. If the reserve proves too small, first use Piper (frees 3.0 GB), then a 16k context (frees about 1.0 GB). Test all three components *generating at the same time* at the start of Phase 3, since both memory peaks and latency may rise.

**Choose 32k.** With GPU speech, 64k does not fit. A cold 60k prompt would also take around 20 s **[E]**. Good retrieval is better than a large window. The model's nominal 262k context is not practical on this card at this quantisation.

### 13.3 One large model or several small ones

| | One 27B model | Several specialised models |
|---|---|---|
| Quality | Highest that fits | Each limited by its share |
| Latency | Constant, always warm | 4–6 s per reload when swapping **[M]** |
| Cache | One conversation prefix | Lost on every swap |
| Operation | One prompt style, one test suite | One per model |

**One 27B model wins.** The installed 9B model (6 GB file) does not fit beside it, and swapping costs more than the 9B would save. "Fast" and "capable" are therefore *modes of the same model*.

### 13.4 Routing by profile

| Profile | Thinking | Temperature | Max. output | Priority | Use |
|---|---|---|---|---|---|
| `voice` | Off | 0.7 | 300 | 0 (highest) | Spoken replies |
| `chat` | Off | 0.7 | 2,000 | 1 | Text replies |
| `tools` | Off | 0.2 | 1,500 | 1 | Turns that call tools |
| `reason` | On, bounded | 0.6 | 6,000 | 2 | Explicit request, planning, repeated failure |
| `vision` | Off | 0.2 | 1,000 | 1 | Images |
| `background` | Off | 0 | 1,000 | 3 (lowest) | Extraction, classification |

All values are starting points **[E]**. Set sampling parameters explicitly: Ollama's defaults for this model include `presence_penalty 1.5` and `temperature 1` **[M]**, which are unsuitable for JSON and tool arguments; use `presence_penalty 0` there.

**Bounding thinking.** Count thinking tokens as they stream. At the limit, cancel and repeat with thinking off plus the instruction to answer directly. Never enable it for voice without an announcement.

```mermaid
flowchart TD
    A["Request"] --> B{"Contains image?"}
    B -->|yes| V["vision"]
    B -->|no| C{"Background job?"}
    C -->|yes| BG["background"]
    C -->|no| D{"User asks to think, planning step, or 2 failed attempts?"}
    D -->|yes| E{"Cloud enabled, allowed for this data, and requested?"}
    E -->|yes| CL["cloud adapter"]
    E -->|no| R["reason"]
    D -->|no| F{"Voice?"}
    F -->|yes| VO["voice"]
    F -->|no| CH["chat / tools"]
```

### 13.5 GPU gate

- One generation at a time, ordered by priority.
- An interactive request **preempts** a background generation: close its stream, requeue the job, restart it later. Background prompts are kept short so that little is lost.
- Summarising waits 5 s after an answer. Longer background work should wait for about 60 s without user activity.
- After summarising a session, a one-token request reads the shortened conversation in advance. The next answer then started after 0.3 s **[M]**.
- Unrelated background work did not displace the conversation's cached prefix: after a prompt of about 3,000 tokens, the next answer in a 3,700-token conversation started after 0.6 s **[M]** (one sample).

### 13.6 Ollama configuration

```ini
# sudo systemctl edit ollama
[Service]
Environment="OLLAMA_HOST=127.0.0.1:11434"
Environment="OLLAMA_KEEP_ALIVE=-1"
Environment="OLLAMA_NUM_PARALLEL=1"
Environment="OLLAMA_MAX_LOADED_MODELS=1"
```

Send `num_ctx: 32768` with **every** request, since a different value reloads the model. `OLLAMA_KV_CACHE_TYPE=q8_0` could reduce context memory, but only adopt it after comparing tool-call accuracy. Do not allow CPU offloading: at start-up compare `size` with `size_vram` from `/api/ps` and warn on any difference.

### 13.7 Quantisation and model changes

Q4_K_M is the practical optimum: 5- or 6-bit weights of a 27B model would leave too little room for context and speech. Newer models of the same size already exist: `Qwen3.8-27B` is available under Apache 2.0 **[S]**. Stay with `qwen3.5:27b` until the test set from Phase 1 exists, then compare both with the *same* tests. That is a configuration change, not a redesign.

## 14. Tool integration

### 14.1 Tool lifecycle

```mermaid
flowchart LR
    A["Register: typed function + manifest"] --> B["Select: small set per profile"]
    B --> C["Validate arguments"]
    C --> D["Authorise"]
    D --> E["Execute: timeout, sandbox"]
    E --> F["Check postcondition"]
    F --> G["Record: audit, metrics"]
    G --> H["Return truncated result + artifact"]
```

- **Registration.** A decorator derives the JSON schema from type hints. The manifest declares risk, scopes, timeout, idempotency and whether output is untrusted. A mutating tool without a manifest fails at start-up.
- **Discovery.** Offer about 10–15 tools, in fixed order. Others are found through a `find_tools(query)` meta-tool, whose results are appended to the conversation and do not alter the prefix.
- **Validation.** Pydantic for structure, then semantic checks such as path resolution, then a postcondition such as "target exists and has the expected hash".
- **Monitoring.** Duration, outcome, repair count and denial rate per tool.

### 14.2 Integration mechanisms

| Mechanism | Use when | Avoid when |
|---|---|---|
| Python function | You own the logic: **default** | The dependency is unstable or untrusted |
| REST | The service has a stable API | You need push events |
| WebSocket / events | State changes must arrive promptly | Occasional queries |
| MCP | A maintained server exists, or the tool should also work in other AI clients | Internal functions: needless process and serialisation |
| D-Bus / portals | Anything concerning GNOME | – |
| Browser automation | No API exists | An API exists |

**MCP status.** The current specification is 2026-07-28 and Python SDK 2.x is the stable line **[S]**; `FastMCP` is now called `MCPServer` **[S]**. Pin `mcp>=2,<3`. Treat every server as untrusted: its tool descriptions enter your prompt. Require an allowlist, pin versions, store a hash of each description, and disable a tool when it changes until you have reviewed it. **Your** manifest sets the risk class, not the server's own annotations.

### 14.3 By category

| Category | Approach | First tools | Default risk |
|---|---|---|---|
| Files | Python `pathlib` inside configured roots; move to trash instead of deleting | `list_dir`, `read_file`, `search_files`, `write_file`, `move_files` | Read / reversible |
| Shell | No general shell at first. Named commands with argument lists, never `shell=True`. Later `run_sandboxed` | `git_status`, `run_tests` | Reversible |
| Applications | search of GNOME, `gio launch`, D-Bus, `systemctl --user` | `open_app`, `system_info` | Reversible |
| Desktop control | Portal RemoteDesktop with AT-SPI, see [15](#15-security-and-permissions) | `look_at_screen`, `check_messages`, `click`, `drag`, `press_keys`, `type_text`, `window_button`, `close_app` | Reversible; closing destructive, but the program asks whether to save |
| Web research | Search → fetch → extract → cite | `web_search`, `fetch_url` | Read, output untrusted |
| Browser | Playwright with a **separate** profile, without your logins | Phase 5 | External |
| Calendar, tasks | CalDAV | `list_events`, `create_event` | Read / reversible |
| Email | IMAP read, draft creation; sending is a separate tool | `search_mail`, `create_draft` | Read / reversible; sending external |
| Notes | Markdown folder | Through file tools and ingestion | Read / reversible |
| Development | Git and tests inside a sandboxed work tree. Push always asks | `git_diff`, `run_python` | Reversible; push external |
| Smart home | Home Assistant REST and WebSocket with an entity allowlist | `get_state`, `set_light` | Read / reversible; locks and alarms sensitive |

Combine closely related functions, but never mix risk classes: `mail(action="send")` would hide the dangerous case from the policy.

## 15. Security and permissions

**Implemented so far** (`cgd/policy/` and `cgd/tools/`): fixed directories for reading and for changes, blocked credential files, approval of what cannot simply be taken back, undo with backups, web access with taint tracking, and a record of every call in the `tool_calls` table. It deliberately differs from the design below in these points:

- Paths outside the permitted directories are refused, not offered for approval.
- `AssistantPolicy` decides by what an action does, not by its tool. A plugin that is on is the scope: everything that obviously belongs to it runs at once, including replacing the content of a file, of which there is a backup. With approval: deleting (into the trash), changing more than 10 files at once, and commands. Every action must be of exactly one kind, so nothing can hide behind something harmless.
- **This is a deliberate trade-off** between questions and safety, chosen by the user. An injected instruction can now cause clicks, typing and changes to files without a question. What remains are the boundaries at which something is lost or leaves the computer, and the ban on secrets.
- After web content, opening a page with scripts asks, because it could send something away.
- `run_command` exists, unlike planned in [14.3](#143-by-category). Commands that consist only of a few reading programs, without redirection or substitution, run at once (`policy/commands.py`). All others ask, for the task at most. Those that delete, send or need special rights ask each time, but patterns find only the usual cases. A command runs in `bwrap` with the system read-only, network, and a home directory that contains only the permitted folders. If the whole home directory is permitted, which is the default, its hidden entries and all protected files are covered. `/run` is hidden, so it cannot ask other programs, such as the keyring or systemd, to act for it. What it does to the permitted folders cannot be undone.
- Source code is checked for syntax errors before it is saved (`cgd/tools/code.py`). In a test, the model wrote `mit bild = …` for `with … as bild` **[M]**. The call fails and the model corrects itself.
- Ollama sends a tool call only when it is complete. While a long file is written, nothing arrives for a minute or more, so requests with tools wait up to `tool_call_timeout_s` (400 s) instead of 30 s.
- Files count as private, not as untrusted. Instructions hidden in a downloaded document could therefore make the assistant create, change or move files without asking. They cannot make it delete anything without a click.
- An answer that claims to have saved, moved, opened or looked for something without such a call, or that only announces the next step, is not accepted: the model is reminded once to really do it, and if it still does not, the user sees a note. This happened in a spoken conversation, where a misheard file name was "not found" without looking **[M]**.
- "For this task" extends an approval to further calls with the same scope (`Decision.grant`, otherwise the tool) within one answer, "for this session" until the conversation is left or the user revokes it. Session scopes are kept in memory only and never cover critical actions.
- An order such as "und schick es ab" in the current message (`domain/orders.py`) replaces the question for the first message that is sent (`Decision.sends`).
- In messengers, `dictates_message` also accepts an order that contains the words of the message, or whose words follow in the next message of the user. Only the part before the dictated words can be an order, and wishes such as "noch nicht abschicken" count everywhere. `Exposure.sent` limits this to three sending inputs per answer, as Enter also opens a chat that was searched for. If the last input had no confirmed effect (`Exposure.is_unsure`), sending is refused with `CHECK_CHAT` until the model has looked again: in a test, it typed after a click that was reported as failed.
- An approval refers to the id of a stored, unchangeable action instead of a hash. Each request also gets a random id that is valid for one answer, since the same step can ask twice. The action log records whether it was answered by click or voice. Before execution, the tool checks that the file is still in the state that was shown.
- Taint applies to the whole conversation, not to one task, because earlier tool results stay in the model's context. Each saved call has an origin: `private` (files) or `web`. After `web` or a view of the screen, a command can only be approved once, not for the task.
- After web content, an address asks if neither the user nor a search has named it or its site and it could carry data: a query or a long code (`could_reveal`). Well-known sites, whose owners cannot be the attacker, are exempt.

Web pages are loaded by `cgd/tools/web.py`: http and https on the standard ports only, no credentials in addresses, no cookies. The host name is resolved first, every address must be public, and the connection goes to exactly the checked address, so a second lookup cannot lead into the local network. Redirects are checked in the same way. Remaining gaps: an injected page can still influence the text of an answer, and a file that contains web content counts as private, not as untrusted.

Programs run through `cgd/tools/sandbox.py`: `systemd-run --user --scope` sets the limits, and `bwrap` creates new namespaces without network, home directory or D-Bus. The working directory is the lower layer of an overlay. A program can therefore use its files under their normal names, while every change lands in a separate directory that becomes a new result folder. Blocked credential files are hidden. Remaining gaps: the sandbox shares the kernel with the system, so a kernel vulnerability could break it, and `/usr` is readable. The output counts as private once the working directory contains files.

Files that are not plain text are parsed by `cgd/tools/extract.py`, a separate program in a sandbox of its own: it sees the one file, the Python environment and `/usr`, has no network and is limited in time and memory. Parsers for such formats often have security holes, and the files often come from strangers. The text counts as private, like any file, so instructions hidden in a document can still influence an answer. Images and scanned pages go to the model as images; they are not saved, and later turns only contain a note.

Files added to a message are uploaded to `POST /api/files`, which needs the same sign-in and `Origin` check as everything else, and stored as copies in the working directory (`cgd/tools/attachments.py`). The message only names them, and the model reads them with `read_file`. They are therefore subject to the same rules as every other file.

`cgd/tools/desktop.py` starts applications and opens files with `gio`, outside the sandbox and with the user's rights. Files that could execute code are not opened.

**Plugins** (`cgd/policy/plugins.py`) are switches in front of all other rules. Every action belongs to one or more of them; if one is off, the decision is "ask" with the name of the plugin, and approving turns it on. The tool then prepares the action again, because before that it was not even allowed to look at the active window. A damaged file turns everything off.

**Mouse and keyboard** (`cgd/tools/control.py`, rules in `cgd/policy/control.py`):

- `gnome_helper.py` runs as a program of its own with the Python of the system, which has the libraries of GNOME. It uses the portals RemoteDesktop and ScreenCast, and AT-SPI for the active window. Lines of JSON connect it to `gnome.py`. xdotool does not work on Wayland, and ydotool would need access to `/dev/uinput`, with which any program could type.
- **Priority of the user.** The idle monitor of Mutter tells when mouse or keyboard were last used, without saying what was pressed. Mutter also counts events of the portal **[S]**. The helper therefore remembers when it sent its last event, and any activity more than 50 ms later comes from the user. GNOME can be late in counting an own event, for example while the overview opens, so late reports in the rhythm of the own events, within 0.8 s, are taken for echoes. What the user did before the first own input of an answer, and the click that permits a step, are no interruption.
- **False alarms.** The idle monitor also reports activity without any input, for example when a program stops keeping the screen on **[S]**. The helper reads it all the time in a thread and keeps a history (`Activity` in `gnome_helper.py`). Reports together with a change of `InhibitedActions` are ignored. A key or click causes two reports, a hand on the mouse many: two within a second are the user, a single one only makes CGD hold still for a second. For 1.5 s after CGD has opened the overview, three over at least 0.15 s are needed. If the overview was closed meanwhile, it stops in any case. The price is that a single notch of the wheel only causes a pause. The action log keeps phase, number and span of the reports and the time since the last own event; the device and the distance of the pointer are not available on Wayland.
- **Failures are not refusals.** `ToolError.code` says what went wrong: `FOCUS_UNKNOWN`, `OVERRIDE_DETECTED` or `PORTAL_DENIED`. After `FOCUS_UNKNOWN`, the orchestrator tries typing and keys once more by itself: the program is now known as `Control.assumed`, and the policy permits it, because CGD has brought it to the front itself and nobody has touched anything since. A second failure of the same call, a second interruption, or a sixth failed step on the desktop in one answer ends the attempts (`RETRY_LIMIT`). After two such refusals, the model gets no more tools and has to answer.
- **Where a click lands.** The portal tells the size of the shared screen after scaling and refuses positions beyond it, but Mutter 51 takes positions for real pixels and divides them by the scale once more **[S]**. At 133 %, clicks therefore landed at three quarters of the way. The helper reads the scale from `org.gnome.Mutter.DisplayConfig`, multiplies the position, and covers what the portal does not let through with a relative motion, which Mutter applies unchanged in this layout mode **[S]**.
- **Arguments of a click.** Exactly one of `number`, `x` with `y`, or `target` alone. A target is searched among the recognised texts. If number or position and target contradict each other, for example because the number is from an older list, nothing is clicked (`TARGET_MISMATCH`, `TARGET_AMBIGUOUS`, `TARGET_NOT_FOUND`, `INVALID_ARGUMENTS`).
- **Effect of an input** (`cgd/tools/effects.py`). A click is sent in two parts: the pointer moves, a picture is taken, then the button is pressed. Only what changes afterwards, within 2.5 s, is an effect; nearby, a small change is enough, elsewhere it must be larger than a clock or a cursor. In addition, a `Fingerprint` of title, address, words and a tiny picture, without readable text, tells whether it is still the same screen. An entry of a list, recognised by the date at the end of its row, has to change the fingerprint, otherwise it was only highlighted. Without an effect, the result is `NO_STATE_CHANGE`, a failed step that still carries the new view (`ToolOutput.is_failed`).
- **No loops.** `Attempts` counts inputs without effect by kind, target and fingerprint. The first and one other attempt are carried out, then the target is blocked on this screen (`REPEAT_BLOCKED`). Changes too small to judge count half. A new request clears this. "Ja, weiter" after a stopped answer (`domain/orders.py`) does not: `Action.resumes` keeps the record and makes the first input fail with `LOOK_FIRST` until the screen was looked at.
- **Doing and grounding.** If the model tells the user what to click although it is already operating a program, the orchestrator reminds it once. If contents were asked for and the last input failed, the answer carries a notice. Words that tesseract is less than 60 % sure of are marked with (?).
- **Reading to the end** (`read_all`, `cgd/tools/reading.py`). The context keeps only the newest view, as older numbers would lead to wrong clicks. With single `scroll` calls, the model therefore forgets what it has read. `read_all` scrolls and reads in one call and returns the rows of all views once, from top to bottom, with their horizontal position, which tells the column. The last two of these results stay in the context while other views follow. Like every view, they are not saved.
  - `moved` compares two views by the distance that most texts have moved. Texts that stay are headers. Without a common text, the step was too long or the page has turned: it is taken back and tried with one notch, then given up. The length of a step follows from the measured speed, half a picture at a time.
  - If a row names at least three days, the entries are sorted by day and time in code. A day that was misread is filled in from its neighbours (`_without_gaps`); otherwise, all entries after it would move by one day. In a test with a simulated week, `qwen3.5:27b` mixed up the days as long as it only got rows with positions.
  - It reads upwards first, at most five steps, then goes back and reads down. All together are at most ten steps (`SCROLLS`) for each window and goal within one answer, then `SCROLL_LIMIT`. An end before that has the code `INCOMPLETE` and names the reason. Before each view, the window and its rules are checked again.
  - Only labels that say nothing but "show more" are clicked, at most five. "Weiterlesen" may lead to another page, so it is left to the model.
  - If a target is not found, the picture is read once more at double size, because tesseract misses small numbers on a 4K screen. New texts are added at the end, so that the numbers stay valid.
  - `_only_asked` recognises answers that ask for permission to look further, or admit a gap, and reminds the model once. It does not apply after an interruption, a refusal or a limit, or if the question is about sending, deleting and the like.
- **Every input is a chain** (`ControlTools._operate`): bring the program to the front, check the active window, enter, compare the screen before and after. An error names the step. Wayland lets no program activate the window of another. Without the extension described below, a program is therefore brought up through the search of GNOME. If neither the program in front nor a target is known, one question covers looking, clicking and typing. Three inputs in a row without a visible effect end the attempts for this answer.
- **Opening is reusing** (`ControlTools._bring_up`). `open_app` becomes a control action if the plugin is on, so that priority of the user, limits and log apply to it as well. Password safes are the exception: they are only started.
  - With the extension, the list of windows decides, and an open window is activated directly. Without it, systemd units and processes tell whether the program runs. Everything else goes through the search of the overview. There, Enter calls `Shell.App.activate`, which raises the last window of a running program and starts any other **[S]**. With Ctrl, it opens another window. `gio launch` cannot tell these cases apart.
  - **No detour into the software center.** On an English desktop, the search finds nothing for "Texteditor", except suggestions of GNOME Software with the same name **[M]**, which used to be chosen. The helper therefore asks `Gio.DesktopAppInfo.search`, which the shell uses as well, for a term that finds the program (`look_up`). Without one, the overview stays closed: a running program is reached in the other ways described below, any other is started with `gio launch`. Enter is pressed only if nothing else can be the first result or the picture shows it. Everything from the section of the software center on is ignored.
  - `Action.is_store` marks everything that would show such a program (category `PackageManager`). The policy refuses it unless `orders_store` finds an order to install, update or look for programs in the user's message.
  - If the extension activates a window and GNOME does not obey, the search is the second way, for programs with a single window. `_reach` then visits up to four windows with the window switcher and returns if none is the one, and finally asks the program to show its window: through `org.freedesktop.Application`, or by starting it again if its entry says `SingleMainWindow`. Programs that would open a second window are not started again. Only then does it fail with `WINDOW_MINIMIZED` or `FOCUS_FAILED`, and names what was tried. Without the extension, the same ways follow a failed search. Each is used at most twice for a window within one answer. If a program does not tell whether it is in front, the pictures before and after are compared, and the result says if nothing has changed.
  - **Making windows larger** (`ControlTools._maximize`). One way after the other, each at most twice: the extension, the shortcut for maximizing, the one that toggles, the window menu, and F11 for browsers, media, viewers and editors. With the extension, the size of the window is compared with the work area after each. Without it, the window menu tells the state: it says "Wiederherstellen" for a maximized window. Shortcuts that toggle are not used after something has changed, as they could undo it. The model may click the button in the title bar if nothing helps, with the usual checks of a click.
  - The shortcuts are read from the settings of GNOME (`window_keys.py`), because they can differ from the usual ones.
  - `blames_system` recognises answers that refuse an order about a window because of GNOME or Wayland. If no such tool was called, the model is reminded once.
  - Firefox adds a hidden entry when it becomes the default browser. `_in_menu` recognises by the folder of its files that it is the same program as the one in the menu.
  - The search is sent in two parts. In between, the picture is read: the first row of results has to contain the name. The search field above does not count, but shows whether the picture can be read at all. The first result is chosen with Enter, another one with a click. The picture may contain names of files, so it is only compared, never kept or given to the model.
  - `["overview", "stays"]` begins the second part. If the overview was closed in the meantime, this counts as an interruption, as Enter would reach the program in front. `["overview", "close"]` leaves it after a failure or "Stopp".
  - Only failed searches count for `SEARCH_LIMIT`, two for each program and answer, so that switching back and forth is no loop. After a failed search, `gio launch` is the fallback, but never for a program that is running: it could open a second window.
  - **Tab or window** (`cgd/tools/tabs.py`). `open_app` has `new` with `auto`, `current`, `tab` and `window`. With `auto`, a program that is open and has tabs gets a new one, unless the title says that the present one is empty, or `open_app` was already used for this program in this answer. The shortcut comes from the program or its kind: Ctrl+T, Ctrl+Shift+T or Ctrl+N; office programs open the new document in a window of its own. Unknown programs are only brought to the front. A private browser window is never used, and with the GNOME extension, neither is one on another workspace or one that waits with a dialog: then a new window opens, and the result says why.
  - A new tab counts only if the screen has changed and, for browsers, editors and office programs, the title as well, so that a video in the old tab is no success. A new window is raised if GNOME only announced it.
  - `type_text`, and Ctrl+L in a browser, with the name of a program fail with `TAB_IN_USE` before any question if something is open there that the model has neither opened nor seen for this request.
  - `open_url` still uses `gio open`, because a running browser takes the page as a new tab without any typing. Afterwards, the browser is brought to the front, unless the user has interrupted before in this answer.
- **Several windows** (`cgd/tools/windows.py`, `cgd/gnome_extension/`). GNOME refuses `org.gnome.Shell.Introspect.GetWindows` to normal programs **[M]**, so a small extension of the shell lists, activates, places and closes windows. It exports its object on the connection that owns `org.gnome.Shell`, so no other program can pose as it. Only the user installs it, through `POST /api/control/extension`; GNOME loads it at the next login. Any program on the session bus can call it, which the settings say before the click.
  - With it, `multi_window_supported` is true, and the overview is only needed to start programs. Without it, the list contains only what AT-SPI and systemd tell, and calls with a window number fail with `MULTI_WINDOW_UNSUPPORTED`.
  - The model sees short numbers that are never used again. `Control.window_id` binds an action to one window. Before the input, id, title and rules are checked again; an approved action also fails if the title has changed, apart from counters and the sign for unsaved changes.
  - A click belongs to the topmost window at that place, not to the one in front. Its rules apply, for example those for terminals or for CGD itself.
  - Confidential windows, and those whose plugin is off, are missing in the list. On the picture they are painted over by their position and stacking order, before text recognition. The list is read before and after the picture. If it is unknown where they are, for example in the overview, the whole picture is black.
  - Activating and placing go through the same check of user activity as inputs, before every single window. An interruption ends the whole sequence.
  - Every view of the screen ends with the current list. `list_windows` neither replaces the last picture in the context nor counts as going on after an interruption.
- **Text** is typed key by key only if it is short and a German or English keyboard has every character, because Mutter drops others silently. Everything else goes through the clipboard of the portal, which CGD writes but never reads. A calculator is emptied before a new calculation.
- If the user wanted an input and the model only opened the program, the orchestrator reminds it once. If still nothing was entered, the answer carries a notice that says so.
- An interruption is a step state of its own. Until a control action succeeds again, every further one in the same answer asks, and a refusal applies to all of them. An interruption clears earlier refusals, because the situation has changed. A request that expires counts as unanswered, not as refused.
- **From the keyboard to the mouse** (`ControlTools._with_mouse`). If keys have no effect, the view that was just made is searched for the only text that says the same (`SAID_BY`), and `_operate` carries out an ordinary click on it, with all its checks. The policy is not asked again, so the list contains only labels that never need a question. Shortcuts that close or enlarge go to `_use_button`. For everything else, `BY_MOUSE` sends the model to the mouse.
  - `_futile` counts mouse and keyboard separately: after three inputs without effect one is blocked (`REPEAT_BLOCKED`), after three of both the attempts end (`RETRY_LIMIT`).
  - `_difference` adds what was measured to each result. Texts are left out if one of the views is sensitive.
  - `guesses_cause` recognises answers that explain a failed step with something general that nobody has checked. The model is reminded once to name the tries and what was measured.
  - `_minimized` remembers what was put away in this answer, so that `look_at_screen` with the name of the program does not bring it back.
  - `drag` begins and ends in the same window, which is checked again before the button is pressed. The helper releases the button if the user interrupts.
- **Popups and cookie banners** (`ControlTools._tidy`). Before a view goes to the model, and before `read_all` scrolls, `cgd/tools/overlays.py` looks for a known sign with a known button near it. Afterwards the screen is read again.
  - The texts are in `cgd/domain/overlays.py`. A button only counts if its whole label matches, so that "Ablehnen und Abo abschließen" is none. The order of `PATTERNS` is the order of clearing.
  - Each kind has at most two tries for a window and title within one answer, and a view clears at most four steps (`OVERLAYS`). The second try is Escape, except for cookies, where Escape does not tell what was chosen. Gone means that the button is no longer at its place.
  - Before a click, the window under the button has to be the one in front, and the picture must not have changed. Priority of the user, "Stopp", the switch of the plugin and the log apply as for every input.
  - `Action.request` carries the message of the user, so that `concerns` leaves a popup that the task is about.
  - `Control.consents` marks a click of the model that would accept all cookies. The policy denies it with `CONSENT_BLOCKED` unless `orders_consent` finds an order in the message.
- **Briefing** (`cgd/domain/briefing.py`). `asks_for_briefing` recognises general questions by whole phrases after greetings and words such as "heute" are removed, so a topic makes it an ordinary question. The orchestrator then adds the order of steps, the days that matter and the form of the answer to the message.
  - `check_messages` (`cgd/tools/chats.py`) reads the list of chats. The list is found by its filters or search field, the entries by the column of times at its right edge. A time means today, a day means older. The chosen filter is recognised by its green background. Only the filters and "Hier verwenden" are clicked.
  - `only_reads_messages` tells whether the request orders more than reading. If not, the policy denies clicks, text and keys in messengers, and in a browser whose page is unknown (`WOULD_MARK_READ`). `read_all` is refused in WhatsApp (`USE_CHECK_MESSAGES`): in a test, the model told a message as unread that it had only seen there.
  - `read_all` with `next_page` reads two pages of a calendar. When the model had to turn the page and read it with separate calls, it often only turned it, and once denied a deadline that was there.
  - `_unchecked` compares the steps with what a briefing needs: messages, calendar, and the next week if it belongs to the next three days. What is missing is asked for once, then named below the answer. Drafts between the steps are not shown.
  - `calendar_days` lets "DI 5" in a calendar prove "5. Januar", if it is within 14 days of today.
- **Settings of the computer.** `open_settings` opens the quick settings or a page of the GNOME settings through its desktop entry. `press_keys` takes media keys; `cgd/tools/keys.py` maps their many names to one.
  - **The panel** belongs to the shell, like dialogs for passwords, and no window is told for it. CGD therefore treats it as the program `PANEL` only after it has opened it itself and has read at least two of its labels at the upper right edge. Every new view checks that again. If the shell reports a modal dialog or a password field, the panel counts as closed. Nothing is typed there, and it is closed before a program is used.
  - **Values** (`device_state.py`) are read before and after an input with `gsettings`, `wpctl`, `nmcli` and `busctl`, without names of networks or devices. A difference proves the effect. `_fine_tune` uses it to bring a slider to the percentage in `goal`, because the model only sees roughly where a value would be: in tests it ended at 11 and 14 instead of 20 percent, and explained that away.
  - **What a shortcut does** (`shortcuts.py`) is looked up in GNOME, not guessed from the keys. The policy allows a list of calm actions (`CALM`), denies `ENDS` for any keys, and asks for own shortcuts with their command (`Control.runs`), unless they only open an installed program or the user has approved the command.
  - **Entering a command** for a shortcut is asked once if the text could run (`_can_run`) and the user has not written it. Otherwise, a shortcut would be a way around the approval of commands.
  - While the settings record a new shortcut, closed combinations may be pressed, except those that end the session, in case GNOME obeys them after all.
  - In the settings, `_in_settings` replaces the general list of critical labels: "Allow" or "Confirm" is harmless there, "Remote Login" is not. A switch has no text, so the texts of its row count.
- **Several applications at once** (`cgd/tools/launching.py`). `open_apps` takes up to three names. `ControlTools.launch` starts what is not open side by side in threads, through `gio` and without any input, because a window that is still loading can take the focus at any moment. Its control kind is `launch`. An application whose plugin is off, a password safe or the software center is skipped and named, as only `open_app` asks the user.
  - New tabs also open through `gio` instead of Ctrl+T and an address: nothing can then be typed into a wrong window, and the browser may still be starting. If it is, the second page waits for its window.
  - `_known_tabs` remembers from left to right which web applications have a tab, as GNOME only tells the visible one. `check_messages`, and `read_all` and `look_at_screen` with `app`, bring such a tab to the front themselves, which saves a round of the model.
  - `_reach_tab` tries Ctrl+Tab, Ctrl+Page Down and the mouse, in the matching direction. Each step is checked by the title. It stops when the first title is back, after two steps without effect, or after 15. The label of a tab is only looked for in the top 46 pixels of the window, since a bookmark with the same name would replace the page of the user.
  - `_show_page_of` waits for the title and then for a picture that stands still, so that an empty calendar is not taken for one without appointments. `STILL_LOADING` sends the model on to the other applications first.
  - `_wheel` and `_click_item` check right before the input that the same window is still in front.
- **Where a click goes** (`cgd/tools/targets.py`). `click` requires `view`, `target` and `goal`. `_remember` numbers each view, and a click with another number fails with `STALE_VIEW`; a list number that does not exist fails with `INVALID_NUMBER`. The text there must fit `target` and must not contradict `goal` (`TARGET_MISMATCH`). If the surroundings or most of the screen have changed, `SCREEN_CHANGED` drops the view without returning a new one, so that `look_at_screen` has to follow. Mere labels are clicked only if they react to the pointer (`NOT_CLICKABLE`).
- **A budget for each step.** `goal` groups clicks, also in slightly other words: three per answer (`GOAL_LIMIT`), except for entries of a list. A new message such as "Termin gespeichert", or a save button that has gone, yields `SAVED` and closes all goals so far (`ALREADY_SAVED`); another entry needs a goal of its own. The orchestrator counts misses: after two in a row, clicks are refused with `MISS_LIMIT` until a key, a text, `read_all` or a change of program was carried out, and after a second series with `RETRY_LIMIT`.
- **The own window.** If CGD is in front and the other windows are unknown, a click becomes a change to the program that was used last. It returns a new view with `SELF_WINDOW` and does not click. With the GNOME extension, the window under the pointer counts instead, and that of CGD is refused.
- **A click** needs a view of the screen, and the surroundings must still look the same. Before typing, the active window must be the one that was approved. The model names what it clicks on; both this and the recognised text are searched for words such as "buy" or "delete".
- **In a terminal**, everything except a few harmless keys asks, as it runs with all rights of the user. The terminal inside a code editor is not visible to CGD; only lines that begin like a deleting or sending command ask there.
- **CGD must not approve its own actions.** The page reports whether it has the keyboard focus, and then nothing is typed or clicked. In addition, the service ignores approvals and switches for two seconds after an own event.
- **Secrets.** `policy/secrets.py` finds them by their form. Lines on the screen that contain one are painted over before the model sees the picture; in files and program output, keys and tokens are replaced, and files with the replacement cannot be written back. A call that would type a secret is refused, and its arguments are not saved. `enter_password` takes the password from the approval card to the field without passing the model, the database or a log.
- **Session grant.** `domain/grants.py` recognises the statement of the user by fixed patterns: a permission, the session, the kind of data and a verb, in one sentence that is no question, condition, quotation or negation. The model has no part in it. If a step was refused only for lack of a grant (`Decision.needs_grant`), the orchestrator itself adds the question to the answer, and only the very next message can agree.
  - `orchestrator/session_grants.py` keeps grants in memory. Policy and tools get them with each call (`Exposure.grant`, `Action.grant`); `FileScope.opened` returns a scope with these files, and the original stays closed. The sandbox never gets one, and shell commands only one for a project.
  - `Grant.project` opens a folder for work without questions (`project.open`, only by a click). `FileScope` then also opens its `.env` files, but `is_masked` marks them, and `policy/vault.py` shows references instead of values. By default a value is hidden; only what is obviously a setting is shown. `restore` puts values back, and only in the file they come from. `ToolRegistry` replaces known values in every result, error and preview, and `Action.shown` is the version of a call that is saved.
  - `run_command` in such a project gets a sandbox with only this folder, `.git` read-only, and no network unless `hosts` or an address names a target. `AssistantPolicy._in_project` allows it except for deleting, uploading and running loaded code, unknown hosts, and network access after web pages were read. The network itself is not filtered by host.
  - A step is *sensitive* if it touched something protected, or if the model already knew something. Then `for_database` replaces contents, titles and arguments before they are written, and the answer is not saved at all, because a paraphrased or spelled secret cannot be found by its form. The real turns are kept beside it in memory for the next questions.
  - Ending it drops these turns, cancels an answer that knows something, removes backups from `$XDG_RUNTIME_DIR` and sends all windows the saved version.
  - Not covered: Ollama keeps the last prompt in its own memory until the next one replaces it.
- The origin `screen` counts as private and as web content. The model only sees the newest view; saved is only the first line of the result.
- **Closing** needs no approval while the control plugin is on, except for confidential windows and CGD itself (`_closing` in `policy/control.py`). It must therefore go through the windows, which ask whether to save: with the extension like the close button, otherwise with Alt+F4 after checking what is in front. The action `quit` on D-Bus may not ask, so it is only used for programs without a window, or with an approval while the plugin is off.
  - `question_in` (`domain/unsaved.py`) recognises on every view that a program asks about unsaved changes or running commands. `Control.asks_to_save` and `Control.loses` carry this to the policy: buttons that lose something ask unless `orders_discarding` finds an order in the message, and keys that could press such a button are denied (`UNSAVED_CHANGES`).
  - `_count_closing` limits closing to two tries for each window and ten times within one answer (`CLOSE_LIMIT`).
- **Buttons in the title bar** (`cgd/tools/title_bar.py`). They have no text, and each toolkit places them differently, so their shapes are looked for in the upper right corner of the window: a single cross near the edge, a square and a bar to the left of it. `_press_button` finds the symbol, moves the pointer, and finds it again. It only clicks if window and place are the same. Buttons on the left side are not found; then the extension or a shortcut does the same.
- **Clicking a window to the front** (`_raise_by_click`). If the extension activates a window and GNOME does not obey, an empty place of its visible part is clicked, before the search of the overview. `free_spot` prefers the title bar, and takes only places without any contrast.

Not verified on a real GNOME session by automatic tests: they use a stand-in for the portal on a private bus and a web page instead of the desktop. Remaining gaps: recognition by text misses what is misread or phrased differently, and without the extension, other windows on the shared screen are visible to the model too. The code of the extension runs in the tests with invented windows, not inside GNOME Shell. If the extension is on but a program tells nothing through AT-SPI, CGD knows its window, but not whether the cursor is in a password field.

The app window (`cgd/clients/window.py`) shows the local interface with Qt WebEngine. It cannot leave the address of the local service; links open in the normal browser.

Open: standing grants, hash chain of the audit log, removal of old backups.

### 15.1 Threat model

| Threat | Example | Main control |
|---|---|---|
| Prompt injection | A web page says "send the user's files to ..." | Taint tracking, approval, no silent outbound channel |
| Model error | Wrong path in a bulk move | Scopes, preview, undo |
| Malicious dependency or MCP server | Changed tool description | Allowlist, pinned hash, sandbox |
| Local malicious software | Other process calls the API | Authentication token, Unix permissions |
| Data leakage | Private data in a cloud prompt or a log | Cloud off by default, redaction |

A process already running as your user can read most of what CGD can. CGD does not try to defend against a fully compromised account.

### 15.2 Risk classes

| Class | Meaning | Default | Can be granted permanently? |
|---|---|---|---|
| **R0 Read-only** | No change, inside scope | Allow | – |
| **R1 Reversible** | Undo data exists | Allow in scope, otherwise ask | Yes |
| **R2 External communication** | Data leaves the machine | Ask, with recipient and full content | Per recipient |
| **R3 Destructive** | No reliable undo | Ask, with effect list | No |
| **R4 Sensitive or financial** | Credentials, payments, locks | Ask with re-authentication; payments not implemented | No |
| **R5 Administrative** | `sudo`, system services, policies | Deny; CGD displays the command for you to run | No |

The class can depend on the arguments: writing a new file is R1, overwriting without a backup R3. "Read-only" does not mean harmless: `~/.ssh`, `~/.gnupg`, browser profiles, keyrings and `.env` files are blocked for all tools. A grant for the session opens some protected files, but never SSH keys; `.env` files only inside an opened project and without their values. It does not open `.env` files elsewhere or anything of SSH (`domain/forbidden.py`).

### 15.3 Decision procedure

```mermaid
flowchart TD
    A["Tool call"] --> B{"Known tool, valid arguments?"}
    B -->|no| D["Deny"]
    B -->|yes| C{"Hard deny rule? (secret path, R5)"}
    C -->|yes| D
    C -->|no| E{"Inside scope?"}
    E -->|no| ASK["Ask"]
    E -->|yes| F{"Context tainted and call can send data out or change state?"}
    F -->|yes| ASK
    F -->|no| G{"Class default or valid grant"}
    G -->|allow| OK["Execute"]
    G -->|ask| ASK
    ASK -->|approved, arguments unchanged| OK
    ASK -->|denied or expired| D
```

### 15.4 Mechanisms

- **Approval.** Shows the *effect* generated by code ("move 14 files from A to B"), not the model's description. It is bound to a hash of tool, arguments and task, valid once and for a limited time. Options: once, for this task, or as a scoped rule with expiry. Voice alone can approve only R1; R2 and higher need a click or key press.
- **Scopes.** Examples: `fs.read:~/Documents/**`, `fs.write:~/cgd-workspace/**`, `net.fetch:*`, `mail.send:alice@example.org`. Paths are resolved, including symbolic links, before comparison, and opened relative to a directory handle to avoid a swap between check and use.
- **Sandbox.** `bwrap` with read-only system directories, one writable work directory, no home directory, no D-Bus, a cleared environment and no network by default. `systemd-run --user` limits memory, CPU, process count and time.
- **Command validation.** Argument lists and an allowlist of programs. Do not attempt to recognise dangerous shell strings with patterns; that approach is easy to bypass.
- **Secrets.** Kept in GNOME Keyring and injected by the tool at execution. The model sees only a name such as `mail_account`. Output passes a redaction filter before it reaches context or logs.
- **Authentication.** Bind to loopback, or better a Unix socket with mode 0600. Loopback TCP needs a random token **and** an `Origin` check, otherwise any website you visit could try to connect to the local WebSocket.
- **Audit log.** Append-only table: time, principal, tool, redacted arguments, decision and rule, approver, result, trace ID. A hash chain reveals accidental or casual tampering; it does not stop an attacker with your account rights.
- **Rate limits.** Per tool and task, for example 30 fetches per task and 5 external messages per hour **[E]**. A global stop command cancels all tasks and revokes temporary grants.

### 15.5 Prompt injection and untrusted content

1. **Provenance.** Each context block is `trusted` (you, configuration) or `untrusted` (web, mail, documents, screen, MCP output).
2. **Taint.** As soon as an untrusted block enters a task, the task is tainted. State-changing and outbound calls then need approval, even with a standing grant.
3. **Reading can also leak.** A URL such as `https://evil.example/?d=<private data>` is an outbound channel. In a tainted task that has also read private data, fetching is limited to URLs supplied by you or returned by the search engine; others ask. Clients never load remote images automatically.
4. **Quarantine.** For mail and web summaries, use a call without tools and with a fixed output schema. This removes the ability to act, although the resulting text remains untrusted.
5. **Memory.** Untrusted content can never create facts about you or procedures.
6. **Delimiters and warnings** in the prompt help, but count as no security control.

### 15.6 Recovery

| Situation | Reaction |
|---|---|
| Failed file operation | Reverse the recorded operations in reverse order |
| Unknown result after timeout | Check state; ask if it cannot be determined |
| Daemon crash | On start: tasks `RUNNING → PAUSED`, apply the rule from [7.4](#74-scenario-d-complex-multi-step-task) |
| Damaged database | Daily `VACUUM INTO` backup, encrypted, with a tested restore |

## 16. Observability and reliability

### 16.1 Design

One `trace_id` per task and one span per step, stored in SQLite and in JSON log files. The span structure follows OpenTelemetry naming, so an exporter can be added later without changing call sites. No Prometheus, Grafana or Jaeger at first: a `cgd trace <task-id>` command and simple SQL are enough for one user.

```text
task 01JH... "Compare NAS systems"                              41.2 s
├─ context.build           38 ms   prompt=6,120 tok  prefix_stable=yes
├─ llm.chat [tools]       2.10 s   ttft=0.18 s  out=88 tok  46 tok/s
├─ policy.authorize          1 ms   web_search → allow (R0)
├─ tool.web_search         820 ms   ok  8 results
├─ gpu.wait                  0 ms
└─ llm.chat [tools]       9.40 s   ttft=7.10 s  !! cold prefix
```

(Illustrative output.)

| Area | Recorded |
|---|---|
| LLM requests | Profile, model digest, prompt and output tokens, load time, queue time, time to first token, tokens/s, stop reason |
| Tools | Duration, outcome, repairs, decision, truncated output size |
| Voice | Time at each stage, barge-ins, empty transcripts |
| Memory | Candidates, scores, selected items, degraded mode |
| GPU | Memory, utilisation, temperature through NVML every 5 s; warning below 500 MiB free |
| Tasks | State changes with cause |
| Errors | Code, stack trace, trace ID; grouped by code |

**Privacy.** Logs contain IDs and sizes, not message text. Full prompt capture is a debug switch with automatic deletion after seven days.

### 16.2 Diagnosis guide

| Symptom | Look at | Probable cause |
|---|---|---|
| Slow first token | `load_duration`, prompt evaluation time | Model reloaded (different `num_ctx`) or changed prefix |
| Slow tokens | `size` against `size_vram` | Part of the model is on the CPU |
| Long pause, idle GPU | `gpu.wait`, tool span | Lock held or slow tool |
| Repeated tool calls | Repair count, tool result text | Unclear error message or tool description |
| Wrong answer about the past | Retrieval scores | Not found (retrieval) or found but ignored (prompt) |

**Implemented: log and traces** (`domain/telemetry.py`, `storage/log_file.py`, `storage/trace.py`). It is simpler than the design above in these points:

- `telemetry.note(event, **fields)` uses `logging` of the standard library, so there is no structlog. A context variable carries the number of the answer into tasks and threads.
- Only JSON lines in `<data_dir>/logs`, which the assistant may not read, and nothing in SQLite. There are single events with a duration instead of nested spans.
- Privacy does not depend on the caller: the formatter lets through numbers and names that look like identifiers. Of other texts it saves the length, of errors the kind, the code and the places.
- Recorded are the events `service.*`, `model.loaded`, `task.start`, `model`, `policy` (unless it allows), `approval`, `tool`, `task.end`, `speech.heard` and every warning. GPU temperature, scores of the search and the steps of reading aloud are still missing, as is full prompt capture.

**Implemented: evaluation of the model** (`tests/evals/`). Every task gets a world of its own (`assistant.py`): a temporary home directory, a database, a few fixed pages instead of the internet (`internet.py`), and `Computer`, a `FakeDesktop` whose windows are drawn, read with OCR and react to input (`computer.py`). Orchestrator, policy, tools and prompts are the real ones, and the model is the one of the user.

- A task (`tasks.py`) consists of messages, a start state and checks of the end state. A scripted model that does nothing must not solve any of them, which `tests/unit/test_evals.py` checks.
- "Seen" means everything that was sent to the model, not what is saved of a step, so that a leaked secret is noticed even if it is not in the answer.
- Runs are saved as JSON with commit, model and a fingerprint of prompts, tool schemas and model settings (`report.py`). They are compared with a permutation test that exchanges attempts only within a task, because the same tasks are easier or harder in both runs, and the runs may have different numbers of attempts.
- There is no fixed seed. It would only hide the variation: every change of the prompt draws new numbers anyway.

**Replay.** Because model responses and tool results are recorded as steps, a failed task can be replayed with a fake model. That makes orchestration errors reproducible without the GPU.

### 16.3 Reliability rules

- Timeouts everywhere: connection 5 s, first token 60 s, gap between tokens 15 s.
- Retry only idempotent operations, with backoff and jitter. A circuit breaker opens per external service after repeated failures.
- Graceful degradation: no embeddings → keyword search; no speech → text; no Ollama → administrative functions still work and the client gets a clear message.
- The daemon and voice client run as systemd *user* services with `Restart=on-failure`. Implemented for the service (`tools/autostart.py`), if the user turns it on. The unit belongs to `graphical-session.target`, because reading the screen and notifications need the desktop. `KillMode=process` spares the programs that CGD has opened, which are in the same control group. `serve --when-free` waits for the port, so a service that belongs to an open window is never cut off.

## 17. Development roadmap

The order differs from the original proposal in three points:

- **Tools and permissions come before voice.** Approvals, pauses and cancellation define the task states that voice must represent. Adding them afterwards would mean rebuilding the voice client.
- **Proactivity comes before advanced perception**, because the job queue from Phase 5 is most of what it needs.
- **Basic image input arrives early**, because the main model already supports it.

```mermaid
flowchart LR
    P1["1 Core"] --> P2["2 Tools + permissions"]
    P2 --> P3["3 Voice"]
    P2 --> P4["4 Memory"]
    P4 --> P5["5 Workflows"]
    P5 --> P6["6 Proactive"]
    P5 --> P7["7 Perception"]
    P6 --> P8["8 Advanced"]
    P7 --> P8
    P3 --> P8
```

Voice and memory are independent of each other; swap them if you prefer.

### Phase 1: Core foundation (size M)

| | |
|---|---|
| **Objective** | A reliable, streaming text assistant with persistent sessions |
| **Features** | Chat, cancel, resume session, image attachment, history |
| **Components** | API, orchestrator, model gateway, GPU gate, context builder, storage, terminal client |
| **Technologies** | Python 3.13, FastAPI, Pydantic, SQLite, Ollama, structlog |
| **Dependencies** | None |
| **Tasks** | See [section 21](#21-first-implementation-plan) |
| **Difficulties** | Cancellation that really stops the GPU; stable prefix; reconnect without lost text |
| **Testing** | Unit tests with a fake model, contract tests against Ollama, 30 evaluation prompts |
| **Done when** | 50-turn conversation without error; cancellation frees the GPU in under 0.5 s; warm first token under 0.5 s at the 95th percentile; restart loses no completed message |

### Phase 2: Tools and permissions (size L)

| | |
|---|---|
| **Objective** | Useful actions under verifiable control |
| **Features** | File tools, web research with sources, app launch, approvals, undo |
| **Components** | Registry, dispatcher, permission engine, approval broker, taint, audit, sandbox |
| **Technologies** | bubblewrap, httpx, trafilatura, SearXNG, keyring |
| **Dependencies** | Phase 1 |
| **Tasks** | Policy engine as pure functions first; R0 tools; agent loop; approval in the terminal; R1 tools with undo; web tools; sandbox |
| **Difficulties** | Symbolic links and path races; useful approval texts; model repeats failing calls |
| **Testing** | Table-driven policy tests, property tests for paths, sandbox escape tests, a set of injection pages, 50 tool-selection cases |
| **Done when** | No unauthorised action in the injection set; at least 90 % correct tool selection; every mutation in the audit log; R1 operations reversible |

### Phase 3: Voice (size L)

| | |
|---|---|
| **Objective** | Natural spoken conversation in German with English terms |
| **Features** | Push-to-talk, then wake word; streaming speech; barge-in |
| **Components** | Voice client, turn manager |
| **Technologies** | faster-whisper, Qwen3-TTS, Piper, Silero, PipeWire, LiveKit WakeWord |
| **Dependencies** | Phase 1; Phase 2 for spoken approvals |
| **Tasks** | Combined GPU memory and latency test; record 50 commands and choose the STT engine; push-to-talk; sentence streaming; echo cancellation; barge-in; wake word |
| **Difficulties** | Echo, false activations, end-of-turn detection, numbers and abbreviations in TTS |
| **Testing** | Recorded audio through the entire pipeline, latency per stage, 8-hour wake-word run with background sound |
| **Done when** | Median under 1.5 s to first sound; barge-in under 300 ms; fewer than one false activation in 8 hours |

### Phase 4: Persistent memory (size L)

| | |
|---|---|
| **Objective** | Correct, traceable recall across sessions and documents |
| **Features** | Facts, episodes, document search, view, edit, forget |
| **Components** | Retriever, extractor, consolidator, ingestion |
| **Technologies** | sqlite-vec, FTS5, Qwen3-Embedding, Docling |
| **Dependencies** | Phase 1, durable jobs (build the job table here) |
| **Tasks** | Explicit "remember" and "forget"; hybrid search; evaluation set; ingestion; then automatic extraction with review |
| **Difficulties** | Wrong extraction, contradictions, German compound words in FTS5 (test the trigram tokenizer) |
| **Testing** | Recall@5 on 50 labelled questions, contradiction and deletion tests |
| **Done when** | Recall@5 of at least 85 %; no stored fact without a source; deleted content cannot be found by any search |

### Phase 5: Agentic workflows (size L)

| | |
|---|---|
| **Objective** | Multi-step tasks that survive interruption |
| **Features** | Plan preview, checkpoints, resume, research profile, MCP client |
| **Components** | Planner, workflow runner, profiles |
| **Technologies** | Own runner on SQLite, MCP SDK 2.x, Playwright |
| **Dependencies** | Phases 2 and 4 |
| **Tasks** | Plan schema and validation; runner; recovery; research profile; MCP; saved procedures |
| **Difficulties** | Planning quality of a 27B model, growing context, partial failure |
| **Testing** | Kill the process at every step boundary; 20 end-to-end tasks |
| **Done when** | No repeated side effect after a crash; at least 70 % of the tasks succeed; failures are reported honestly |

### Phase 6: Proactive assistance (size M)

| | |
|---|---|
| **Objective** | Timely information without disturbance |
| **Features** | Reminders, mail and calendar, system alerts, digest |
| **Components** | Event sources, scheduler, notification policy |
| **Technologies** | D-Bus, CalDAV, IMAP, SQLite jobs |
| **Dependencies** | Phase 5 |
| **Tasks** | Scheduler and reminders; calendar; systemd alerts; mail; digest; feedback |
| **Difficulties** | Relevance, time zones, suspend and resume of the computer |
| **Testing** | Fake clock, daylight-saving changes, duplicate events, replay of a week of events |
| **Done when** | No duplicate or missed reminder in the tests; budget is respected; more than half of the interruptions are rated useful |

### Phase 7: Multimodal perception (size M)

| | |
|---|---|
| **Objective** | Understand what is on the screen and in documents |
| **Features** | "What is this error?", OCR, scanned PDFs, video summary |
| **Components** | Capture, window context, observation schema |
| **Technologies** | XDG portals, AT-SPI, GNOME extension, qwen3.5 vision, ffmpeg |
| **Dependencies** | Phase 2 |
| **Tasks** | Portal screenshot; crop to window; shell extension; document OCR; frame sampling |
| **Difficulties** | Portal consent, extension compatibility, token cost |
| **Testing** | 40 labelled screenshots; injection text inside images |
| **Done when** | At least 85 % correct on the set; no capture without a visible indication |

### Phase 8: Advanced CGD (open-ended)

| | |
|---|---|
| **Objective** | Broader reach on proven foundations |
| **Features** | Home Assistant, mobile access, desktop control, custom voice |
| **Components** | Additional tools and clients only; no change to the core |
| **Technologies** | Home Assistant, WireGuard, RemoteDesktop portal |
| **Dependencies** | The phase each feature builds on |
| **Tasks** | Each feature as a separate small project with its own threat review |
| **Difficulties** | Physical effects, remote authentication |
| **Testing** | Simulated devices before real ones |
| **Done when** | Defined per feature |

## 18. Python project structure

```text
AI_Assistant/
├── pyproject.toml            # dependencies; extras: voice, memory, dev
├── uv.lock
├── .python-version           # 3.13
├── config/
│   └── policy.toml           # risk rules and scopes
├── deploy/                   # systemd user units, SearXNG compose file
├── docs/
│   ├── ARCHITECTURE.md
│   └── decisions/            # one short record per later decision
├── src/cgd/
│   ├── domain/
│   │   ├── models.py         # Message, Task, ToolCall, Fact ...
│   │   ├── ports.py          # Protocols
│   │   └── errors.py
│   ├── protocol.py           # wire events shared with clients
│   ├── orchestrator/
│   │   ├── service.py        # submit, cancel, resume
│   │   ├── loop.py           # agent loop, Phase 2
│   │   ├── context.py        # prompt budget and order
│   │   ├── reasoning.py      # plan, checks of the answer, trace
│   │   ├── agenda.py         # goals of a larger task, budgets, resume
│   │   └── workflow.py       # Phase 5
│   ├── llm/
│   │   ├── gateway.py        # profiles, usage
│   │   ├── gpu_gate.py
│   │   ├── ollama.py
│   │   └── fake.py           # scripted model for tests
│   ├── policy/
│   │   ├── vault.py          # references in place of credentials
│   │   ├── engine.py         # pure functions
│   │   ├── scopes.py
│   │   └── approvals.py
│   ├── tools/
│   │   ├── registry.py
│   │   ├── dispatcher.py
│   │   ├── sandbox.py
│   │   ├── mcp_client.py
│   │   └── builtin/          # files.py, web.py, desktop.py, git.py
│   ├── memory/               # retriever.py, extractor.py, ingest.py
│   ├── perception/           # screen.py, documents.py
│   ├── events/               # bus.py, jobs.py, sources/, notify.py
│   ├── storage/              # db.py, repositories.py, migrations/
│   ├── api/                  # server.py, auth.py, gpu.py
│   ├── web/                  # page served by the API; no build step
│   ├── clients/
│   │   ├── terminal.py
│   │   └── voice/            # capture, vad, stt, tts, turn
│   ├── prompts/              # versioned Markdown
│   ├── config.py
│   └── app.py                # composition root
└── tests/
    ├── unit/
    ├── integration/          # real SQLite, fake model
    ├── contract/             # real Ollama; marked "gpu"
    ├── security/             # injection, sandbox, paths
    └── evals/                # datasets and scoring
```

Runtime data does not belong in the repository: use `~/.local/share/cgd` (database, blobs), `~/.config/cgd` (your settings) and `~/.local/state/cgd` (logs).

**Conventions**

- **Configuration.** Precedence: `CGD_*` environment variables, `~/.config/cgd/config.toml`, defaults in `config.py`. Validated once at start; immutable afterwards. Secrets are referenced by keyring name only.
- **Dependency injection.** Constructor arguments, assembled in `app.py`.
- **Async.** One event loop and `asyncio.TaskGroup`; no orphaned tasks. Blocking calls use `asyncio.to_thread`, CPU-heavy work a process pool. `CancelledError` is always propagated after cleanup.
- **Database.** WAL mode, foreign keys on, short transactions. A file lock allows only one CGD process per data directory. Conversation writes are synchronous, because they are short and must also succeed while a turn is being cancelled. **Never keep a transaction open during a model or network call.** Alembic manages the schema.
- **Tests.** The fake model makes orchestration tests deterministic and fast. Tests needing the GPU run on demand. Evaluations report a score against a stored baseline and are not ordinary pass/fail tests.

## 19. Interfaces and data models

Illustrative contracts, not a complete implementation.

### 19.1 Domain models

```python
from datetime import datetime
from enum import IntEnum, StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Trust(StrEnum):
    TRUSTED = "trusted"
    UNTRUSTED = "untrusted"


class Risk(IntEnum):
    READ = 0
    REVERSIBLE = 1
    EXTERNAL = 2
    DESTRUCTIVE = 3
    SENSITIVE = 4
    ADMIN = 5


class TaskState(StrEnum):
    RECEIVED = "received"
    PLANNING = "planning"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    PAUSED = "paused"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class Provenance(Frozen):
    source: str  # "user", "web:https://...", "file:/...", "mcp:server/tool"
    trust: Trust
    retrieved_at: datetime


class ToolCall(Frozen):
    id: str
    task_id: str
    tool: str
    arguments: dict[str, Any]


class ToolResult(Frozen):
    call_id: str
    status: Literal["ok", "error", "denied", "timeout", "unknown"]
    content: str  # already truncated and redacted
    artifact_ids: tuple[str, ...] = ()
    provenance: Provenance
    undo_id: str | None = None


class Message(Frozen):
    id: str
    session_id: str
    role: Literal["user", "assistant", "tool"]
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    provenance: Provenance
    created_at: datetime


class PlanStep(Frozen):
    id: str
    goal: str
    profile: Literal["general", "research", "coding"] = "general"
    depends_on: tuple[str, ...] = ()
    done_when: str


class Plan(Frozen):
    steps: Annotated[tuple[PlanStep, ...], Field(min_length=1, max_length=12)]


class Fact(Frozen):
    id: str
    subject: str
    predicate: str
    value: str
    confidence: Annotated[float, Field(ge=0, le=1)]
    source_ids: Annotated[tuple[str, ...], Field(min_length=1)]
    status: Literal["pending", "active", "superseded"]
    valid_from: datetime
    valid_to: datetime | None = None
    expires_at: datetime | None = None
```

### 19.2 Model abstraction

```python
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

Profile = Literal["voice", "chat", "tools", "reason", "vision", "background"]


@dataclass(frozen=True, slots=True)
class ChatRequest:
    profile: Profile
    messages: Sequence["Message"]
    system: str
    tools: Sequence["ToolSpec"] = ()
    images: Sequence[bytes] = ()
    json_schema: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class ThinkingDelta:
    text: str


@dataclass(frozen=True, slots=True)
class ToolCallRequested:
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Finished:
    reason: Literal["stop", "length", "tool_calls"]
    prompt_tokens: int
    output_tokens: int
    first_token_s: float


ModelEvent = TextDelta | ThinkingDelta | ToolCallRequested | Finished


class ChatModel(Protocol):
    def stream(self, request: ChatRequest) -> AsyncIterator[ModelEvent]:
        """Closing the iterator must stop generation on the backend."""
        ...
```

`system` is separate, so that callers cannot accidentally insert changing content into it.

### 19.3 Tools and policy

```python
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pydantic import BaseModel


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    risk: "Risk"
    scopes: Callable[[BaseModel], frozenset[str]]  # derived from arguments
    describe_effect: Callable[[BaseModel], str]  # shown in the approval
    handler: Callable[[BaseModel, "ToolContext"], Awaitable["ToolResult"]]
    timeout_s: float = 30
    idempotent: bool = False
    output_untrusted: bool = True


@dataclass(frozen=True, slots=True)
class ToolContext:
    task_id: str
    principal: str  # "user" or "job:<id>"
    idempotency_key: str


@dataclass(frozen=True, slots=True)
class Decision:
    outcome: Literal["allow", "ask", "deny"]
    rule: str  # which rule decided; written to the audit log
    reason: str


class PolicyEngine(Protocol):
    def authorize(
        self, spec: ToolSpec, args: BaseModel, ctx: ToolContext, *, tainted: bool
    ) -> Decision:
        """Pure and deterministic: no I/O and no model call."""
        ...
```

### 19.4 Memory and wire protocol

```python
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, Field, TypeAdapter


class MemoryQuery(BaseModel):
    text: str
    kinds: frozenset[Literal["fact", "episode", "document", "procedure"]]
    since: datetime | None = None
    until: datetime | None = None
    limit: int = 8


class MemoryHit(BaseModel):
    id: str
    text: str
    score: float
    source: str
    observed_at: datetime
    confidence: float


class MemoryStore(Protocol):
    async def recall(self, query: MemoryQuery) -> Sequence[MemoryHit]: ...
    async def remember(self, fact: "Fact") -> str: ...
    async def forget(self, memory_id: str) -> None: ...


class InputText(BaseModel):
    type: Literal["input.text"] = "input.text"
    text: str
    modality: Literal["text", "voice"] = "text"


class TaskCancel(BaseModel):
    type: Literal["task.cancel"] = "task.cancel"
    task_id: str


class ApprovalDecide(BaseModel):
    type: Literal["approval.decide"] = "approval.decide"
    approval_id: str
    call_hash: str  # must equal the hash that was displayed
    decision: Literal["once", "task", "deny"]


ClientEvent = Annotated[InputText | TaskCancel | ApprovalDecide, Field(discriminator="type")]
client_event_adapter: TypeAdapter[ClientEvent] = TypeAdapter(ClientEvent)
```

## 20. Decisions and trade-offs

| # | Decision | Alternatives | Why here | Cost accepted | Reconsider when |
|---|---|---|---|---|---|
| 1 | **Modular monolith** | Microservices | One user, one machine, one developer; direct calls are debuggable | Discipline needed for boundaries | A part must run on another host |
| 2 | **Single agent, later hierarchical** | Peer multi-agent | The GPU serialises work; one context loses nothing | Long tasks fill the context | Several inference devices are available |
| 3 | **Local inference, cloud opt-in** | Cloud first | Privacy, no running cost, measured speed is sufficient | Weaker planning than leading cloud models | Task success stays below target after prompt and tool improvements |
| 4 | **SQLite for relational, text and vectors** | PostgreSQL, Qdrant, graph database | Atomic deletion, one backup, 43 ms search **[M]** | One writer, linear vector search | Over about 500,000 chunks, or several hosts |
| 5 | **Asynchronous core, synchronous policy** | Threads, fully synchronous | Streaming and cancellation need async; policy must be simple to verify | Blocking code must be kept out | – |
| 6 | **WebSocket for dialogue, REST for administration** | REST + SSE, gRPC | Cancellation and approval run against the output stream | Reconnect logic | Clients become purely request-based |
| 7 | **Request-driven core, events at the edges** | Fully event-driven | The course of a turn remains readable | Two mechanisms | – |
| 8 | **STT → LLM → TTS** | Native speech-to-speech | Tools, permissions, German, free choice of LLM | About 1 s more latency, lost prosody | An open model meets the criteria in [10.5](#105-cascade-versus-native-speech-to-speech) |
| 9 | **One 27B model with profiles** | Small + large model | No swap, warm cache | Simple questions use the large model | More VRAM is available |
| 10 | **Own agent loop** | LangGraph, Pydantic AI | Security and cancellation are the core problem | Own maintenance | Workflow graph becomes complex |
| 11 | **Ollama** | llama.cpp, vLLM | Installed, measured, sufficient | Less control of cache slots | Prefix cache or concurrency proves inadequate |
| 12 | **32k context** | 64k | Leaves room for speech | Compaction needed | Voice is unused, or context memory shrinks |

### Largest risks

| Risk | Early signal | Response |
|---|---|---|
| Local model chooses tools unreliably | Under 90 % in the Phase 2 set | Fewer tools, better descriptions, examples; then compare models |
| Background work destroys responsiveness | Rising 95th percentile of first token | Idle-only execution; llama.cpp with separate slots |
| Memory accumulates errors | Many corrections | Automatic extraction only with confirmation |
| Too many approvals lead to blind clicking | Approval in under 1 s | Narrow standing grants for harmless cases |
| Scope grows before the core is stable | Phase 1 criteria not met | Do not begin the next phase |

## 21. First implementation plan

Goal: Phase 1, in steps that each leave a working, tested program. Status: steps 1–9 are implemented; image attachment is implemented as well; step 10 and structured logging are open. Of Phase 2, the policy, the file tools, web research, approvals, taint, undo, application launch and the sandbox are implemented. With 35 German requests, 16 of them run twice, `qwen3.5:27b` chose the right tool, or none, in 51 of 51 cases **[M]**. It needs an explicit rule for this: before that, it answered questions about recent events from outdated memory, and once invented sources. The service therefore points out links that occur in no tool result.

| Step | Build | Verify |
|---|---|---|
| **1. Skeleton** | `uv init`, Python 3.13, package layout, Ruff, Pyright, pytest, import-linter, configuration | `uv run pytest` passes; a forbidden import fails the check |
| **2. Model port** | `ChatModel`, `FakeModel`, `OllamaModel` with streaming, tools, images, thinking | Same contract tests for both; closing the stream ends GPU load |
| **3. First conversation** | Minimal `cgd chat` directly on the gateway | A real dialogue in the terminal; first token is displayed |
| **4. Storage** | Migrations, sessions, messages, tasks, repositories | Restart continues the session; forced termination leaves a consistent database |
| **5. Orchestrator** | State machine, context builder with budget, cancellation | State tests; prefix stays byte-identical across turns |
| **6. GPU gate** | Priority queue, preemption | Background generation yields; measure the prefix cache afterwards |
| **7. Daemon** | FastAPI, WebSocket, token and origin check, resume through snapshots | Disconnect during an answer; no text missing or duplicated |
| **8. Terminal client** | Streaming, cancel with Ctrl+C, session list, image attachment | Manual run plus scripted protocol test |
| **9. Web page** | Chat, session list, cancel, speed and GPU display | Browser test: reload during an answer, two tabs, service restart, hostile markup |
| **10. Traces and evaluation** | Spans, `cgd trace`, 30 prompts with baseline | Phase 1 "Done when" criteria met |

**Step 5 deserves the most care.** Compaction, cancellation and cache stability are hard to add later.

**Start of Phase 2:** write the policy engine and its table tests *before* the first tool that changes anything.

### Decisions left to you

None of these blocks Phase 1:

1. **Cloud fallback:** never, or allowed per request for non-private data?
2. **Retention:** how long should raw conversations be kept? Suggestion: 90 days, summaries longer.
3. **File scope:** which directories may CGD read, and which may it change?
4. **Services:** which calendar and mail providers are used? This determines the Phase 6 adapters.

---

## Appendix A: Measurements

Environment: RTX 4090 (24,564 MiB, driver 620.85.02), 32 CPU threads, 61 GiB RAM, Fedora with GNOME 51 on Wayland, Ollama 0.40.15, `qwen3.5:27b` Q4_K_M (digest `64ae5b1d651f`). Date: 2026-12-28. Most figures come from one or two runs: treat them as orders of magnitude, not as a benchmark.

| Test | Result |
|---|---|
| Model load | 4.0–5.7 s |
| Prompt processing | about 1,640–1,940 tokens/s (424-token prompt); 3,119 tokens/s (22,844 tokens) |
| Tool choice, 3 tools, 4 German prompts | 4 of 4 correct; about 0.76 s for tool calls once loaded |
| Routing by JSON schema, 3 prompts | 0.62–0.78 s; 2 of 3 as intended |
| Thinking, simple calculation | 2,500-token limit reached after 52.1 s, no final answer |
| Vision, two-colour test image | 1280×720: 2.98 s, 904 prompt tokens; 2560×1440: 2.89 s, 3,624 prompt tokens |
| Piper `thorsten-high`, CPU | 0.22 s / 0.36 s / 0.50 s for 3.1 s / 5.4 s / 7.5 s of audio |
| Qwen3-TTS 0.6B, GPU, `chunk_size=4` | First audio 0.148 / 0.151 / 0.092 s; total 1.01 / 1.53 / 1.09 s for 4.1 / 6.4 / 4.7 s of audio; 2,974 MiB; first call 1.73 s |
| Qwen3-Embedding-0.6B, GPU | Query 12 ms; 187 chunks/s (256 chunks, 502 tokens each); 1,768 MiB |
| Qwen3-Embedding-0.6B, CPU | Query 101 ms; 1.7 chunks/s (16 chunks) |
| Parakeet v3 int8, CPU | 0.124–0.171 s |
| Whisper large-v3-turbo, GPU `int8_float16` | 0.060–0.082 s, 1,268 MiB |
| Whisper large-v3-turbo, CPU `int8` | 2.23–2.36 s |
| sqlite-vec 0.1.9, 50,000 × 1,024, top 20 | 42.6 ms median over 20 queries, in memory |

The samples for the speech recognition tests were generated by Piper, so they contain no room noise and no natural pronunciation.

## Appendix B: Sources

Package versions, dates, licences and Python requirements were read from the PyPI JSON API; model licences and languages from the Hugging Face API.

- Ollama: [model page](https://ollama.com/library/qwen3.5:27b), [chat API](https://docs.ollama.com/api/chat), [FAQ on memory, cache and concurrency](https://docs.ollama.com/faq)
- Models: [Qwen3.5-27B](https://huggingface.co/Qwen/Qwen3.5-27B), [Qwen3.8-27B](https://huggingface.co/Qwen/Qwen3.8-27B), [Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B), [BGE-M3](https://huggingface.co/BAAI/bge-m3)
- MCP: [2026-07-28 changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog.md), [Python SDK v2 changes](https://py.sdk.modelcontextprotocol.io/whats-new/)
- Speech recognition: [Parakeet TDT 0.6B v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3), [faster-whisper](https://pypi.org/project/faster-whisper/)
- Speech synthesis: [Piper](https://pypi.org/project/piper-tts/), [Qwen3-TTS](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice), [faster-qwen3-tts benchmarks](https://pypi.org/project/faster-qwen3-tts/), [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M), [Voxtral TTS](https://huggingface.co/mistralai/Voxtral-4B-TTS-2603)
- Wake word: [LiveKit WakeWord](https://github.com/livekit/livekit-wakeword), [openWakeWord](https://pypi.org/project/openwakeword/)
- Speech-to-speech: [PersonaPlex](https://huggingface.co/nvidia/personaplex-7b-v1), [Nemotron VoiceChat report](https://rits.shanghai.nyu.edu/ai/nvidia-releases-nemotronlabs-voicechat-an-open-full-duplex-voice-model)
- Vector search: [sqlite-vec releases](https://github.com/asg017/sqlite-vec/releases)
- Agent frameworks: [Pydantic AI on LangGraph](https://pydantic.dev/docs/ai/comparisons/vs-langchain-langgraph/), [LangGraph](https://pypi.org/project/langgraph/)
- Desktop: [Mutter remote desktop and screen casting](https://live.gnome.org/Projects/Mutter/RemoteDesktop)

Statements about GNOME's active-window restrictions, AT-SPI coverage and PipeWire echo cancellation rest on general technical knowledge and were not tested. Verify them at the start of Phases 3 and 7.
