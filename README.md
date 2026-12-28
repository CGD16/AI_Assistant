# My Own AI Assistant – CGD

> **Building a personal, intelligent, multimodal AI assistant inspired by JARVIS from Iron Man.**

CGD is a personal AI assistant designed to go beyond traditional chatbot capabilities. The goal is to create an intelligent, modular, and extensible system that can understand natural language, maintain long-term memory, reason about complex tasks, interact with applications, and autonomously execute workflows.

The long-term vision is to develop an AI system that acts as an intelligent interface between the user and their digital environment.

---

## Vision

The ultimate goal of CGD is to create a personal AI assistant that feels like a natural extension of the user's digital environment.

Inspired by JARVIS, CGD aims to combine conversational intelligence, persistent memory, autonomous task execution, multimodal perception, and intelligent automation into one unified system.

Instead of simply answering questions, CGD should be able to understand context, identify user intentions, determine appropriate actions, and execute tasks with minimal user intervention.

The system will be developed incrementally, starting with a functional conversational assistant and gradually evolving into a sophisticated personal AI platform.

## Core Capabilities

The architecture is designed around the following capabilities:

### 1. Natural Voice Interaction

- Speech-to-Text (STT)
- Text-to-Speech (TTS)
- Natural voice conversations
- Wake-word detection
- Real-time audio processing
- Streaming responses
- Voice interruption handling

### 2. Intelligence and Reasoning

- Integration of local and cloud-based Large Language Models (LLMs)
- Context-aware conversations
- Task planning and decomposition
- Function calling and tool execution
- Multi-step workflow execution
- Intelligent model selection and routing

### 3. Persistent Memory

- Short-term conversational memory
- Long-term persistent memory
- Episodic and semantic memory
- User preferences and personal context
- Retrieval-Augmented Generation (RAG)
- Semantic search across previous interactions and documents
- Memory consolidation and retrieval

### 4. Autonomous Agents and Automation

- Central AI orchestrator
- Modular agent architecture
- Specialized agents for specific tasks
- Tool discovery and execution
- Web research
- File and document management
- Application integration
- Automated workflows
- Human-in-the-loop approval

### 5. Multimodal Perception

- Image understanding
- Computer vision
- Optical Character Recognition (OCR)
- Screen understanding
- Camera integration
- Video analysis
- Document processing

### 6. Proactive Assistance

- Background monitoring
- Event detection
- Intelligent notifications
- Scheduled tasks
- Context-aware recommendations
- Integration with external applications and services

---

## System Architecture

CGD follows a modular architecture that separates interaction, intelligence, memory, perception, and execution.

The central orchestrator coordinates the individual components and determines how incoming requests should be processed.

```mermaid
flowchart TD
    USER["User"]

    subgraph UI["Interaction Layer"]
        VOICE["Voice Interface"]
        TEXT["Text Interface"]
        DESKTOP["Desktop Interface"]
    end

    subgraph AUDIO["Audio Processing"]
        STT["Speech-to-Text"]
        TTS["Text-to-Speech"]
        WAKE["Wake Word Detection"]
    end

    subgraph CORE["Intelligence Layer"]
        ORCH["CGD Orchestrator"]
        LLM["LLM Runtime"]
        PLANNER["Task Planner"]
        ROUTER["Model Router"]
    end

    subgraph MEMORY["Memory Layer"]
        SHORT["Working Memory"]
        LONG["Long-Term Memory"]
        VECTOR["Vector Database"]
        KNOWLEDGE["Knowledge Base"]
    end

    subgraph AGENTS["Agent and Tool Layer"]
        AGENT["Agent Runtime"]
        REGISTRY["Tool Registry"]
        EXEC["Tool Execution"]
    end

    subgraph PERCEPTION["Perception Layer"]
        VISION["Vision Models"]
        OCR["OCR"]
        SCREEN["Screen Understanding"]
    end

    subgraph EXTERNAL["External Systems"]
        WEB["Web and APIs"]
        OS["Operating System"]
        APPS["Applications"]
        IOT["Smart Home / IoT"]
    end

    USER --> UI
    VOICE --> AUDIO
    AUDIO --> ORCH
    TEXT --> ORCH
    DESKTOP --> ORCH

    ORCH <--> LLM
    ORCH <--> PLANNER
    ORCH <--> ROUTER

    ORCH <--> MEMORY
    LONG <--> VECTOR
    KNOWLEDGE <--> VECTOR

    ORCH <--> AGENTS
    AGENT --> REGISTRY
    REGISTRY --> EXEC
    EXEC --> EXTERNAL

    UI --> PERCEPTION
    PERCEPTION --> ORCH

    ORCH --> TTS
    TTS --> USER
```

### Architectural Principles

- **Modularity:** Every major subsystem has a clearly defined responsibility.
- **Extensibility:** New models, tools, and capabilities can be integrated without redesigning the entire system.
- **Local-first:** Prefer local execution for privacy, control, and reduced external dependencies.
- **Asynchronous execution:** Support concurrent operations and responsive interactions.
- **Security:** Sensitive operations require explicit authorization.
- **Incremental development:** Start with essential functionality and introduce complexity only when needed.

The initial implementation will use a modular monolithic architecture rather than prematurely introducing microservices.

---

## Technology Stack

The following technologies are candidates for the initial architecture.

| Component | Technology | Responsibility |
|---|---|---|
| Language | Python | Primary development language |
| Backend | FastAPI | API and backend infrastructure |
| Validation | Pydantic | Data models and validation |
| LLM Runtime | Ollama / llama.cpp | Local LLM inference |
| Model Routing | LiteLLM | Unified model interface |
| Agent Orchestration | LangGraph | Stateful agent workflows |
| Speech-to-Text | faster-whisper | Audio transcription |
| Text-to-Speech | Piper / Kokoro | Speech generation |
| Voice Activity Detection | Silero VAD | Speech detection |
| Wake Word | openWakeWord | Wake-word detection |
| Embeddings | Sentence Transformers | Semantic representations |
| Vector Database | Qdrant | Semantic memory retrieval |
| Database | PostgreSQL / SQLite | Persistent structured data |
| Automation | MCP / Python Tools | External tool integration |
| Computer Vision | Hugging Face / PyTorch | Visual perception |
| Containerization | Docker | Reproducible deployment |

The final technology stack will be selected based on compatibility, performance, resource consumption, and maintainability.

## Hardware

The initial development environment includes:

| Component | Specification |
|---|---|
| GPU | NVIDIA RTX 4090 |
| VRAM | 24 GB |
| Operating System | Fedora Linux |
| Programming Language | Python |
| Primary Development Environment | Linux |

The GPU will primarily be used for local LLM inference, speech processing, embeddings, and multimodal AI workloads.

Model selection and quantization strategies will be optimized for the available GPU memory.

---

## Development Roadmap

CGD will be developed incrementally through several implementation phases.

<details>
<summary><strong>Phase 1 – Core Foundation</strong></summary>

**Objective:** Establish the basic backend and conversational intelligence.

- Set up the Python project structure.
- Implement the FastAPI backend.
- Integrate a local LLM.
- Build a basic text interface.
- Implement conversation management.
- Introduce configuration management and logging.

**Expected result:** A functional text-based AI assistant.

</details>

<details>
<summary><strong>Phase 2 – Voice Interaction</strong></summary>

**Objective:** Enable natural voice conversations.

- Integrate Speech-to-Text.
- Integrate Text-to-Speech.
- Implement microphone input.
- Add Voice Activity Detection.
- Implement wake-word detection.
- Support streaming responses.
- Add interruption handling.

**Expected result:** A voice-enabled personal AI assistant.

</details>

<details>
<summary><strong>Phase 3 – Tool Integration</strong></summary>

**Objective:** Allow CGD to interact with external systems.

- Implement a tool registry.
- Add function calling.
- Integrate web research.
- Implement file operations.
- Add application integrations.
- Introduce permission management.

**Expected result:** CGD can execute practical tasks instead of only generating responses.

</details>

<details>
<summary><strong>Phase 4 – Persistent Memory</strong></summary>

**Objective:** Give CGD the ability to remember relevant information.

- Implement working memory.
- Implement long-term memory.
- Integrate a vector database.
- Build a RAG pipeline.
- Add semantic retrieval.
- Implement memory consolidation.

**Expected result:** Context-aware conversations across multiple sessions.

</details>

<details>
<summary><strong>Phase 5 – Agentic Workflows</strong></summary>

**Objective:** Enable complex multi-step task execution.

- Introduce task planning.
- Implement stateful workflows.
- Add specialized agents where necessary.
- Implement intermediate result handling.
- Add execution monitoring.
- Introduce human approval mechanisms.

**Expected result:** CGD can independently execute structured workflows.

</details>

<details>
<summary><strong>Phase 6 – Multimodal Intelligence</strong></summary>

**Objective:** Enable CGD to understand visual information.

- Image understanding.
- OCR.
- Screen capture and analysis.
- Camera integration.
- Document understanding.
- Video analysis.

**Expected result:** CGD can process information beyond text and audio.

</details>

<details>
<summary><strong>Phase 7 – Proactive Assistance</strong></summary>

**Objective:** Allow CGD to assist without requiring every action to be explicitly requested.

- Background workers.
- Event-driven architecture.
- Scheduled tasks.
- Intelligent notifications.
- Context-aware recommendations.
- Monitoring of selected information sources.

**Expected result:** CGD can proactively identify relevant events and opportunities to assist.

</details>

<details>
<summary><strong>Phase 8 – Advanced Integration</strong></summary>

**Objective:** Expand CGD into a comprehensive personal AI platform.

- Smart-home integration.
- Advanced operating system interaction.
- Extended application integrations.
- More sophisticated autonomous workflows.
- Advanced personalization.
- Improved multimodal capabilities.

**Expected result:** A highly integrated personal AI assistant inspired by JARVIS.

</details>

---

## Initial Project Structure

The project will follow a modular Python architecture.

```text
cgd/
│
├── src/
│   ├── api/
│   │   ├── routes/
│   │   └── dependencies.py
│   │
│   ├── core/
│   │   ├── orchestrator.py
│   │   ├── config.py
│   │   └── context.py
│   │
│   ├── llm/
│   │   ├── client.py
│   │   ├── router.py
│   │   └── prompts/
│   │
│   ├── agents/
│   │   ├── base.py
│   │   └── runtime.py
│   │
│   ├── audio/
│   │   ├── stt.py
│   │   ├── tts.py
│   │   ├── vad.py
│   │   └── wakeword.py
│   │
│   ├── memory/
│   │   ├── working_memory.py
│   │   ├── long_term_memory.py
│   │   ├── embeddings.py
│   │   └── retrieval.py
│   │
│   ├── tools/
│   │   ├── registry.py
│   │   ├── executor.py
│   │   └── integrations/
│   │
│   ├── perception/
│   │   ├── vision.py
│   │   ├── ocr.py
│   │   └── screen.py
│   │
│   ├── workflows/
│   ├── events/
│   └── infrastructure/
│
├── tests/
├── scripts/
├── data/
├── configs/
├── docs/
│
├── .env.example
├── .gitignore
├── pyproject.toml
├── README.md
└── main.py
```

This structure is an initial architectural proposal and will evolve as the system develops.

---

## Security and Privacy

Security is a fundamental requirement.

CGD should follow a permission-based execution model.

Important principles:

- Local processing whenever practical.
- Secure storage of API keys and credentials.
- No unrestricted shell access by default.
- Explicit approval for destructive operations.
- Validation of tool inputs and outputs.
- Isolation of potentially dangerous operations.
- Logging of tool executions.
- Protection against prompt injection and malicious external content.
- Clear separation between model-generated instructions and trusted system permissions.

The LLM may propose actions, but the execution layer is responsible for validating and authorizing them.

---

## Engineering Philosophy

The development of CGD follows several important principles:

1. Build a working foundation before introducing complex agent architectures.
2. Prefer reliable and understandable components over unnecessary abstraction.
3. Keep the system modular and replaceable.
4. Use local AI models wherever practical.
5. Introduce autonomous execution gradually.
6. Treat memory as a dedicated subsystem rather than simply storing entire conversations.
7. Design security and permissions into the system from the beginning.
8. Test every subsystem independently.
9. Measure latency, resource consumption, and reliability.
10. Prioritize practical functionality over attempting to reproduce fictional capabilities.

---

## Getting Started

Requires [uv](https://docs.astral.sh/uv/) and a running [Ollama](https://ollama.com) server.

```bash
ollama pull qwen3.5:27b
uv sync
uv run cgd web             # chat in the browser, http://localhost:8765
uv run cgd                 # chat in the terminal, /hilfe lists the commands
uv run pytest              # unit tests
uv run pytest -m gpu       # tests against the real model
uv run pytest -m network   # tests against real websites
```

Settings can be changed in `~/.config/cgd/config.toml` or with `CGD_*` environment variables, for example `CGD_MODEL`. With conda instead of uv:

```bash
conda env create -f environment.yml      # once
conda activate cgd
cgd web                                  # the same commands without "uv run"
python -m pip install --group dev        # only for tests and checks
```

Both can run at the same time and share their conversations. The service only accepts connections from this computer, and a browser has to be signed in once through `uv run cgd web`.

### What the assistant may do with files

| | Default | Setting |
|---|---|---|
| Read | `~/Documents`, `~/Downloads`, `~/Desktop/Projekte` and the working directory | `CGD_READ_DIRS='["~/Documents"]'` |
| Create, copy, move, change | only `~/cgd-workspace`, and only after you approve | `CGD_WRITE_DIR` |
| Never | credentials such as `.env`, SSH keys, password files, `.git`, browser data | – |

Every change can be undone, as long as the file has not been changed since. The assistant has no tool to delete files or run programs.

### Internet search

The assistant searches through [SearXNG](https://docs.searxng.org), which runs in a container on this computer and passes queries on to several search engines. No account or API key is needed. To set it up, with Docker installed:

```bash
echo "SEARXNG_SECRET=$(openssl rand -hex 32)" > deploy/searxng/.env    # once
docker compose -f deploy/searxng/compose.yaml up -d                   # start
docker compose -f deploy/searxng/compose.yaml down                    # stop and remove
```

The container starts again together with Docker until it is stopped. It only accepts connections from this computer, at `http://127.0.0.1:8888`; `CGD_SEARXNG_URL` selects another instance. Without it, everything except searching still works.

| | Without asking | Only after you approve |
|---|---|---|
| Search | as long as no files were read in the conversation | afterwards, because the query could contain private data |
| Read a web page | addresses that you typed or that a search returned | all other addresses, one at a time |
| Change files | – | always; after web content was read, each change separately |

Addresses in the local network are never loaded. The assistant sees the text of a page, without JavaScript, logins or PDF. Search queries reach the search engines, and the pages it opens see your IP address. It is told to name its sources; links that do not occur in any result are pointed out below the answer. Search engines sometimes block automated queries, in which case fewer results are returned.

Conversations are stored unencrypted in `~/.local/share/cgd/cgd.db`. The architecture is described in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Project Status

<badge color="info">Phase 1 in progress</badge>

The architecture is defined. Text chat with a local model works in the browser and in the terminal; conversations are saved, and long ones are shortened automatically.

It can read files, change files in one directory with approval, search the internet and read web pages.

Future development will follow the incremental roadmap described above.

---

## Long-Term Vision

CGD is intended to become more than an AI chatbot.

It should become a personal AI system capable of understanding context, remembering relevant information, interacting with the digital environment, executing complex tasks, and providing proactive assistance.

**The goal is simple: Build my own AI Assistent that does everything for me.**

