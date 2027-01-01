# My Own AI Assistant – CGD

> **Building a personal, intelligent, multimodal AI assistant inspired by JARVIS from Iron Man.**

CGD is a personal AI assistant designed to go beyond traditional chatbot capabilities. The goal is to create an intelligent, modular, and extensible system that can understand natural language, maintain long-term memory, reason about complex tasks, interact with applications, and autonomously execute workflows.

The long-term vision is to develop an AI system that acts as an intelligent interface between the user and their digital environment.

**Status:** Phases 2 and 3 are complete, Phase 1 almost, and Phases 4, 5 and 7 have begun. CGD runs as a desktop app, can be spoken to, and remembers what you ask it to. It reads files of all common formats, including PDF, Office and photos, creates documents, tables and programs, tidies up folders, searches the internet, and opens the result in the right application. If you ask for a program that is not installed, it opens the web application in your browser. It plans larger tasks and works through them goal by goal until they are done, by itself or when you click *Agent*, and checks amounts, dates and sources of an answer against what it has really read. It carries out everyday requests by itself and asks only before something that cannot be taken back, such as deleting or sending. If you turn it on, it also operates any other program with mouse and keyboard, across several windows, uses windows that are already open and starts new tasks there in a new tab, brings windows to the front and maximizes them in several ways until one works, uses the buttons in their title bars, closes them without losing unsaved changes, goes on with the mouse if a shortcut has no effect, puts away popups and cookie banners with only the necessary cookies, reads on by itself when something does not fit on the screen, checks before each click that it hits what is meant and afterwards whether it had an effect, and lets go as soon as you touch them yourself. Passwords and other sensitive data stay closed unless you open them for one conversation. You can also open a project for a session: CGD then works, runs and tests there without questions, and uses keys without seeing their values. The language model runs entirely on the local GPU. See [Getting Started](#getting-started) and [Project Status](#project-status).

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

The central orchestrator coordinates the individual components and determines how incoming requests should be processed. The diagram shows the target; [Project Status](#project-status) lists what exists today.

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

The implementation is a modular monolith rather than a set of microservices. The full design is described in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Technology Stack

In use today:

| Component | Technology | Responsibility |
|---|---|---|
| Language | Python 3.13, uv or conda | Development language and environments |
| LLM runtime | Ollama | Local inference on the GPU |
| Model | `qwen3.5:27b` | Conversation, reasoning, tool selection |
| Backend | FastAPI, WebSocket | Local service for all clients |
| Validation | Pydantic | Data models, settings, tool inputs |
| Agent loop | Own implementation | Tool calls, approvals, cancellation |
| Database | SQLite, SQLAlchemy Core, Alembic | Conversations, tool calls, migrations |
| Web search | SearXNG in a Docker container | Searching without account or API key |
| Web reading | httpx, trafilatura | Loading pages and extracting their text |
| Document reading | pypdfium2, openpyxl, Pillow, LibreOffice for older formats | Text and page images from PDF, Office files and photos |
| Interface | HTML, CSS and JavaScript without a build step | Chat in the app and in the browser |
| Speech recognition | faster-whisper with Whisper large-v3-turbo | Turns speech into text on the GPU |
| Calling by name, pauses in speech | Silero VAD and Whisper | Notices "Hey CGD" and the end of a question without a separate model |
| Speech synthesis | Piper with the German voice Thorsten and the English voice John | Reads answers aloud on the processor |
| Language detection | wordfreq | Finds the English words in a German text for the right voice |
| Mouse, keyboard and screen | GNOME RemoteDesktop portal, PipeWire, Tesseract | Operates programs and reads the text on the screen |
| App window | PySide6 with Qt WebEngine | Shows the interface in its own window |
| Sandbox | bubblewrap, systemd | Runs programs without internet or access to personal files |
| Search by words and meaning | SQLite FTS5, multilingual-e5-small with ONNX Runtime | Finds past conversations and passages of documents, on the processor |

Planned:

| Component | Technology | Phase |
|---|---|---|
| Document processing | Docling | 4 |
| External tools | MCP, Playwright | 5 |
| Smart home | Home Assistant | 8 |

The reasons for these choices, and the alternatives considered, are in [section 12 of the architecture](docs/ARCHITECTURE.md#12-technology-stack).

## Hardware

The development environment:

| Component | Specification |
|---|---|
| GPU | NVIDIA RTX 4090 |
| VRAM | 24 GB |
| Operating System | Fedora Linux |
| Programming Language | Python |
| Primary Development Environment | Linux |

The GPU runs the language model, which also looks at images, and the speech recognition. Reading aloud runs on the processor.

The language model occupies about 19 GB of the 24 GB with a context of 32,768 tokens and generates about 50 tokens per second. How CGD makes sure that the GPU is used is described in [Using the GPU](#using-the-gpu).

---

## Development Roadmap

CGD is developed incrementally. Tools and permissions come before voice, because approvals and cancellation define what the voice interface has to represent.

<details>
<summary><strong>Phase 1 – Core Foundation</strong> (almost complete)</summary>

**Objective:** Establish the basic backend and conversational intelligence.

- [x] Set up the Python project structure.
- [x] Implement the FastAPI backend.
- [x] Integrate a local LLM.
- [x] Build a basic text interface.
- [x] Implement conversation management.
- [x] Introduce configuration management.
- [x] Add a web interface.
- [x] Add a desktop app.
- [ ] Offer the app as a download.
- [x] Add structured logging and traces.
- [x] Measure the real model with fixed tasks, and compare each run with the last.
- [x] Attach files and images to messages.

**Expected result:** A functional text-based AI assistant.

</details>

<details>
<summary><strong>Phase 2 – Tools and Permissions</strong> (complete)</summary>

**Objective:** Allow CGD to interact with external systems.

- [x] Implement a tool registry.
- [x] Add function calling.
- [x] Integrate web research.
- [x] Implement file operations.
- [x] Read PDF, Office files and images.
- [x] Launch applications.
- [x] Open the web application if a program is not installed, and check that it has loaded.
- [x] Introduce permission management.
- [x] Ask only before what cannot be taken back, with approvals for a step, a task or a session.
- [x] Undo changes to files.
- [x] Run programs in a sandbox.
- [x] Switch areas of the computer on and off as plugins.
- [x] Operate programs with mouse and keyboard.
- [x] Check the effect of every click, and stop repeating what does not work.
- [x] Know and operate several windows.
- [x] Reach and maximize windows of every program, with several ways one after the other.
- [x] Put away popups and cookie banners, with the necessary cookies only.
- [x] Go on with the mouse if a shortcut has no effect, and drag with it.
- [x] Operate the quick settings and the settings of GNOME, and measure what has changed.
- [x] Sum up calendar and unread messages when asked what is new, without opening a chat.
- [x] Start up to three applications at the same time, and find their tabs again.
- [x] Use the buttons in title bars, and close windows without a question but without losing changes.
- [x] Open sensitive data for one session only.

**Expected result:** CGD can execute practical tasks instead of only generating responses.

</details>

<details>
<summary><strong>Phase 3 – Voice Interaction</strong> (complete)</summary>

**Objective:** Enable natural voice conversations.

- [x] Integrate Speech-to-Text.
- [x] Integrate Text-to-Speech.
- [x] Implement microphone input.
- [x] Add Voice Activity Detection.
- [x] Implement wake-word detection.
- [x] Support streaming responses.
- [x] Add interruption handling.
- [x] Approve steps by voice.

**Expected result:** A voice-enabled personal AI assistant.

</details>

<details>
<summary><strong>Phase 4 – Persistent Memory</strong> (in progress)</summary>

**Objective:** Give CGD the ability to remember relevant information.

- [x] Implement working memory.
- [x] Remember and forget on request, with a view to change and delete everything.
- [x] Search past conversations.
- [x] Find chats in the sidebar by words, date or a description.
- [x] Rename chats and pin them to the top.
- [x] Sort chats into sections and projects, archive them, and undo deleting one.
- [x] Store vectors, in SQLite instead of a separate vector database.
- [x] Build a RAG pipeline for the user's documents.
- [x] Add semantic retrieval.
- [ ] Implement memory consolidation.

**Expected result:** Context-aware conversations across multiple sessions.

</details>

<details>
<summary><strong>Phase 5 – Agentic Workflows</strong> (begun)</summary>

**Objective:** Enable complex multi-step task execution.

- [x] Introduce task planning.
- [x] Check answers against what was really read before they are shown.
- [x] Work through a plan goal by goal, judge every step, and go on after an interruption.
- [ ] Implement stateful workflows that survive a restart.
- [ ] Add specialized agents where necessary.
- [x] Implement intermediate result handling.
- [x] Add execution monitoring.
- [x] Introduce human approval mechanisms.
- [x] Open a project for one session, with approvals only for the unexpected.

**Expected result:** CGD can independently execute structured workflows.

</details>

<details>
<summary><strong>Phase 6 – Proactive Assistance</strong> (begun)</summary>

**Objective:** Allow CGD to assist without requiring every action to be explicitly requested.

- [x] Reminders, with notifications of the desktop.
- [x] Scheduled tasks, such as a daily briefing.
- [x] Running in the background after login.
- [ ] Event-driven architecture.
- [ ] Intelligent notifications.
- [ ] Context-aware recommendations.
- [ ] Monitoring of selected information sources.

**Expected result:** CGD can proactively identify relevant events and opportunities to assist.

</details>

<details>
<summary><strong>Phase 7 – Multimodal Intelligence</strong> (begun)</summary>

**Objective:** Enable CGD to understand visual information.

- [x] Image understanding.
- [x] OCR.
- [x] Screen capture and analysis, as part of operating programs.
- [ ] Camera integration.
- [x] Document understanding.
- [ ] Video analysis.

**Expected result:** CGD can process information beyond text and audio.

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

## Project Structure

```text
AI_Assistant/
├── cgd.py                # starts the app: python cgd.py
├── src/cgd/
│   ├── app.py            # command line, connects all parts
│   ├── config.py         # settings
│   ├── protocol.py       # messages between service and clients
│   ├── domain/           # data models and interfaces
│   ├── orchestrator/     # conversation flow, plans, checks of answers, approvals, session grants
│   ├── llm/              # Ollama, GPU access
│   ├── policy/           # what is allowed: files, web, plugins, sensitive data
│   ├── tools/            # files, web, sandbox, applications, mouse and keyboard, memory
│   ├── speech/           # speech recognition, reading aloud, calling by name
│   ├── storage/          # SQLite and migrations
│   ├── api/              # HTTP and WebSocket server, sign-in
│   ├── clients/          # app window, terminal
│   ├── gnome_extension/  # tells CGD the open windows, only if you turn it on
│   ├── web/              # interface shown in the app and the browser
│   └── prompts/          # instructions for the model
├── deploy/searxng/       # container for the search engine
├── docs/ARCHITECTURE.md
├── tests/                # unit, contract tests against real services, evals for the model
├── environment.yml       # conda
├── pyproject.toml
└── uv.lock
```

Import rules between these packages are checked with `cd src && uv run lint-imports ../pyproject.toml`. A directory for perception is added when the camera or video need one.

---

## Security and Privacy

Security is a fundamental requirement.

CGD follows a permission-based execution model. What applies today is described under [When CGD asks](#when-cgd-asks), and in more detail for [files](#what-the-assistant-may-do-with-files), [programs and commands](#running-programs-and-starting-applications), [plugins](#plugins-what-the-assistant-may-use), [sensitive data](#opening-sensitive-data-for-one-session) and [opened projects](#letting-cgd-work-in-a-project-without-questions).

Important principles:

- Local processing whenever practical.
- Secure storage of API keys and credentials.
- No unrestricted shell access by default.
- Few questions, but one before CGD deletes or buys something, or sends something without your order, as far as it recognises this.
- Validation of tool inputs and outputs.
- Isolation of potentially dangerous operations.
- Logging of tool executions.
- Limits on the damage of hidden instructions in web pages, mails and files. They cannot be ruled out, see [what this means](#when-cgd-asks).
- Clear separation between model-generated instructions and trusted system permissions.

The LLM may propose actions, but fixed rules in code validate and authorize them.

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

CGD cannot be downloaded as a finished app yet, so it is started from this folder. It requires Linux, [uv](https://docs.astral.sh/uv/) and a running [Ollama](https://ollama.com) server. The default model needs a GPU with 24 GB of memory. Searching the internet also needs Docker, see [Internet search](#internet-search), running programs needs `bubblewrap` and systemd, and reading PDF, Office files and images needs `bubblewrap`.

```bash
ollama pull qwen3.5:27b    # once
uv sync                    # once, and after updates
python cgd.py              # start the app
```

`cgd.py` finds the libraries installed by `uv sync` by itself, so no environment has to be activated. On start, it loads the model [onto the GPU](#using-the-gpu). Closing the window ends CGD, unless it [runs in the background](#running-in-the-background). Links open in the normal browser.

Other commands:

```bash
uv run cgd web             # chat in the browser, http://localhost:8765
uv run cgd                 # chat in the terminal, /hilfe lists the commands
uv run cgd trace           # how the last answers came about, and what failed
uv run cgd autostart on    # run in the background after login; off, restart, status
uv run pytest              # unit tests
uv run pytest -m gpu       # tests against the real model
uv run pytest -m network   # tests against real websites
uv run pytest -m memory    # memory limit of the sandbox; GNOME then warns that memory is full
uv run tests/evals/run.py  # how well the real model solves fixed tasks
```

Settings can be changed in `~/.config/cgd/config.toml` or with `CGD_*` environment variables, for example `CGD_MODEL`. All settings are listed in [config.py](src/cgd/config.py). With conda instead of uv:

```bash
conda env create -f environment.yml      # once
conda activate cgd
python cgd.py                            # the other commands work without "uv run"
python -m pip install --group dev        # only for tests and checks
```

App, browser and terminal can be used at the same time and share their conversations. The app and the browser start with a new chat; earlier conversations are in the sidebar, which ☰ or Ctrl+B hides and shows; the app remembers which. If a service is already running, the app connects to it, so after an update an old one has to be stopped first, or [restarted](#running-in-the-background) if it runs in the background. The service only accepts connections from this computer, and a browser has to be signed in once through `uv run cgd web`.

### Running in the background

CGD can start after login and run without a window, so that [reminders and scheduled tasks](#reminders-and-scheduled-tasks) come on time. This is off until you turn it on:

- **In the app:** *Einstellungen → Im Hintergrund → Nach dem Anmelden im Hintergrund starten*. CGD cannot click this switch itself.
- **In the terminal:** `python cgd.py autostart on`

| Command | What it does |
|---|---|
| `python cgd.py autostart on` | Turns it on, and starts CGD in the background at once |
| `python cgd.py autostart off` | Turns it off, and ends CGD in the background at once |
| `python cgd.py autostart restart` | Loads the current version, after every update or change of the code. *Neu starten* below the switch does the same |
| `python cgd.py autostart` | Shows whether it is on |

What changes:

- `python cgd.py` only opens the window, and closing it does not end CGD.
- If a window is still open when you turn it on, the service in the background takes over as soon as you close it.
- After a crash, CGD starts again by itself. Programs that it has opened stay open, also when it ends.
- The model stays in the GPU memory as long as you are logged in, about 19 GB with the default one.

What to keep in mind:

- **After every update or change of the code**, click *Neu starten* or run `python cgd.py autostart restart`. Otherwise the old version goes on. The same applies wherever this README says to restart CGD. The button only appears while CGD runs in the background. While an answer is running, it does nothing and says so. The window connects again by itself, with the same conversation and the text you were writing; files added to it have to be added again.
- **Before the first scheduled briefing**, click *Geplant → Jetzt ausführen* once. GNOME may ask again whether CGD may see and operate the screen, because the service is a different program to it. At 8 in the morning, the briefing would be stuck there.
- **The switch in the app** turns it off for the next login. If CGD is running in the background, it goes on until you log out.
- Settings belong in `~/.config/cgd/config.toml`, because environment variables of a terminal do not apply to the service.
- If you move the project folder, turn it off and on again.

It is a user service of systemd, `~/.config/systemd/user/cgd.service`. `journalctl --user -u cgd` shows its messages.

### Using the GPU

CGD loads the model onto the GPU in the background as soon as it starts, so the first question does not have to wait for it. Until then, the sidebar shows *(nicht geladen)*. If the model is not completely on the GPU, CGD loads it once more. If that does not help, the sidebar shows in red how much of it is there, for example *(nur 0 % auf der GPU)*, and answers are slow. There are two usual reasons:

- **Other programs occupy the GPU memory.** The model needs about 19 GB. Close them and start CGD again.
- **Ollama started before the graphics driver was ready**, for example after an update of the kernel. Ollama looks for the GPU only when it starts, so run `sudo systemctl restart ollama` and start CGD again.

On Fedora with the NVIDIA driver from RPM Fusion, which is built by `akmods`, the second reason can be avoided for good. Run `sudo systemctl edit ollama`, enter the following lines, and restart Ollama:

```ini
[Unit]
After=akmods.service

[Service]
ExecStartPre=-/usr/bin/nvidia-modprobe -c 0 -u
```

The model stays on the GPU after CGD is closed, so that the next start is fast. `ollama stop qwen3.5:27b` frees the memory.

### What the assistant may do with files

| | Default | Setting |
|---|---|---|
| Read | everything in your home folder, with all subfolders | `CGD_READ_DIRS='["~/Documents"]'` |
| Create, copy, move, open | the same, at once. Without a named folder, new files go to `~/cgd-workspace` | `CGD_WRITE_DIRS`, `CGD_WRITE_DIR` |
| Replace the content of a file | the same folders, at once; can be undone | |
| Delete, or change more than 10 files with one step | the same folders, only after you approve | |
| Never, except [for one session](#opening-sensitive-data-for-one-session) | credentials such as password files and tokens, `.git` | – |
| Only in a project that you [open for the session](#letting-cgd-work-in-a-project-without-questions), without showing the values | `.env` files | – |
| Never, not even for one session | `.ssh` and SSH keys, wherever they are | – |
| Never | hidden files and folders directly in your home folder, such as `~/.ssh`, `~/.config` and `~/.zshrc`: SSH keys, browser data and settings of programs | – |

A keyword is enough to find a folder or file: "Öffne den FAU-Ordner", "Was liegt bei Skylab?". Folders come first, and small differences in spelling do not matter. Templates such as `.env.example` and `.example.env` are open, the `.env` itself only in a project that you open for the session.

Every change can be undone, as long as the file has not been changed since. Deleting moves files to the trash of the desktop, and the assistant cannot empty it. An existing file is never replaced by copying or moving. Only folders that may be read can be changed. To make a folder read-only, leave it out of `write_dirs` in `~/.config/cgd/config.toml`, for example `write_dirs = ["~/Documents", "~/Downloads"]`. `.git` folders stay blocked, so the history of your projects cannot be changed.

### When CGD asks

What belongs to a plugin that is on runs without questions: reading, searching, navigating, clicking, dragging, typing, all ordinary shortcuts, closing windows, drafts, and creating or changing files. Naming a program or website is enough, for example "Such in Gmail nach der Rechnung und schreib einen Entwurf". This covers everything that opens from there: mails, links, redirects, other domains, and other programs that the task needs. In a list of mails or files, words such as "Bestellung" are only a subject, so opening the entry does not ask. CGD asks only here:

| | How long your approval lasts |
|---|---|
| Deleting, dragging something to the trash, changing many files or entries at once, buying, publishing, installing, granting permissions | this step |
| Sending a message to others, unless your request already says so, such as "Schreib Anna … und schick es ab". That covers one message. In a messenger, [dictating it is enough](#dictating-messages). | this step |
| Discarding unsaved changes, unless your request says so, such as "Schließ den Editor, ohne zu speichern" | this step |
| Closing confidential windows, such as a password manager or online banking, or CGD itself. Everything else [closes at once](#closing-windows-and-programs). | this step |
| Shell commands that change something, and input in a terminal | the task, if you choose so; commands that delete, send or need special rights, and all of them after web pages or the screen were read, are shown one by one. In a [project that you open for the session](#letting-cgd-work-in-a-project-without-questions), most run without asking |
| The window in front is unknown, and no program was named | the task or the session; a spoken "Ja" covers the task |
| Going on after you have used mouse or keyboard yourself | this step |
| Passwords and other sensitive data | see [below](#opening-sensitive-data-for-one-session) |
| A plugin is off | until you turn it off again |
| Remembering something you did not ask for, and forgetting | this step |
| After web pages were read: opening an unknown address that carries data, or a page with scripts | this step |
| In an opened project: a command that wants to reach an unknown address, or the internet at all after web pages were read | this step, the task or the session |

#### Dictating messages

In a messenger such as WhatsApp, Telegram, Signal, Slack or Teams, CGD sends a message without a question once you have said what it should contain: "Schreib Anna auf WhatsApp: Ich komme später" or "Antworte ihm, dass es passt". If you only say "Schreib Anna", CGD asks for the words and sends them after your answer.

- **To stop before sending**, say so: "… aber noch nicht abschicken", "zeig es mir erst" or "als Entwurf".
- **CGD still asks** if you only named a topic ("eine nette Nachricht zum Geburtstag"), if the window is unknown, after you have used mouse or keyboard yourself, if the text could contain sensitive data, and after three sending steps in one answer. Enter in the search for a contact counts as one.
- **E-mails and posts** still need "… und schick es ab".
- **If the last click or key had no confirmed effect**, CGD has to look at the screen again before it sends, as another chat could still be open.
- CGD does not take back a sent message. The model is told to check the open chat first, but it can pick the wrong one if names are similar.

*Für diese Sitzung erlauben* lasts until you leave the conversation, quit CGD, or say "Sperr das wieder". It is not saved, and the terminal client does not offer it. A request that nobody answers expires after 30 minutes, and the step is not carried out. If you refuse, CGD looks for another way, and after two refusals of the same kind it does not ask again in this answer.

**What this means:** a web page, an e-mail or a file can contain hidden instructions, and the model might follow them. Clicks, text, changes to files and closing windows are then no longer stopped by a question, only the steps in the table. Search queries can contain words from your files or from the memory. What sends, deletes or buys is recognised by the labels of buttons and by key combinations, which has gaps: an unlabelled symbol, Enter on a selected button, or a web messenger whose title is not visible. Turn off plugins that you do not need, and use Escape or the mouse to stop CGD.

### Giving it tasks

Say what you want in everyday language. CGD chooses the tools, a file name, a file type and an application, works through the steps by itself, and tells you at the end what it did and where the result is.

| You say | What happens |
|---|---|
| "Programmiere einen Taschenrechner im Ordner Dokumente" | writes `taschenrechner.py` there and opens it in your code editor |
| "Schreib eine Kündigung für mein Fitnessstudio" | creates a Word file and opens it |
| "Mach mir eine Tabelle mit meinen Fixkosten" | creates an Excel file with formulas |
| "Räum meine Downloads auf" | looks at the folder, creates subfolders and moves the files |
| "Recherchiere … und speichere mir eine Notiz" | searches, reads pages, saves a note with sources |
| "Wie viel Speicherplatz habe ich noch?" | checks the state of the computer |
| "Welche Termine habe ich morgen im Kalender?" | opens the calendar, scrolls through the whole day by itself and then answers; needs the calendar plugin and [mouse and keyboard control](#operating-programs-with-mouse-and-keyboard) |
| "Was steht an?", "Gibt's was Neues?", "Was habe ich verpasst?" | reads your calendar and the unread WhatsApp messages of today, and sums up both; see [the briefing](#asking-what-is-new) |
| "Öffne Gmail und fass mir die erste Nachricht zusammen" | opens the page, clicks on the mail, and reads it once it is really open; needs [mouse and keyboard control](#operating-programs-with-mouse-and-keyboard) |
| "Öffne Firefox" | brings the window to the front if Firefox is already open, otherwise starts it; the first needs mouse and keyboard control as well |
| "Wie lange ist meine Kündigungsfrist?" | finds the passage in your rental agreement and names the document; see [searching](#searching-past-conversations-and-documents) |
| "Vergleiche alle Rechnungen im Ordner Strom und schreib einen Bericht" | makes a [plan](#planning-and-checking-its-own-answers), reads every file, adds up with a program, writes the report and checks its numbers |
| "Was hatten wir letzte Woche besprochen?" | looks through your earlier conversations |
| "Lösch alle Rechnungen in meinen Downloads" | shows the list and waits for your approval |

- Python, JSON, TOML and shell files with syntax errors are not saved; the assistant has to correct them first. Libraries that a Python program needs but that are missing are pointed out. Whether a program does what you want is not guaranteed.
- Word, OpenDocument and PDF files need LibreOffice. They can be created, but not changed afterwards.
- If the model claims to have done something without doing it, it is told to really do it. If that does not help, a note below the answer says so.
- It cannot install software or empty the trash. Settings of the computer are changed [in the panel and the settings of GNOME](#settings-of-the-computer), not by commands.

### Asking what is new

"Was steht an?", "Gibt's was Neues?", "Was habe ich verpasst?" and similar questions without a topic start a briefing. CGD opens WhatsApp and the calendar [at the same time](#several-applications-at-once), without asking first, reads one after the other, and answers in two short parts that can be read aloud:

- **Kalender:** appointments and deadlines of today and the next three days, with time and title. If the week ends before that, the next one is read as well.
- **WhatsApp:** unread messages since midnight. Short ones are quoted, several are summed up by contact or group.

If there is nothing in one part, or if it could not be read, the answer says so. It needs [mouse and keyboard control](#operating-programs-with-mouse-and-keyboard). In a test with a simulated calendar and WhatsApp, an answer took about 25 to 30 seconds.

- **Nothing is marked as read.** Opening a chat would do that, so CGD reads only the list of chats: it chooses the filter *Ungelesen*, scrolls the list, and then goes back to *Alle*. During a briefing, clicks on chats, typing and Enter in messengers are blocked by fixed rules, unless your request asks for them, such as "Was steht an? Öffne auch den Chat von Anna".
- **The list shows little:** only the last message of each chat, and long ones are cut off. CGD says so. For the rest, ask it to open the chat, which marks it as read.
- A chat that is already open on the right can be marked as read by WhatsApp itself as soon as its window comes to the front.
- Without the filter, CGD recognises unread chats by their green time and misses muted ones. Archived chats are never included.
- You log in to WhatsApp Web yourself, with the phone. If WhatsApp is open in another tab, CGD presses *Hier verwenden*.
- It uses Google Kalender in the browser. For another calendar, tell it once: "Merk dir, dass ich den GNOME-Kalender benutze". Calendar programs need the calendar plugin.
- "Was gibt es Neues in der Welt?" still searches for news.

### Planning and checking its own answers

CGD plans larger tasks and checks its answers. Everyday requests such as scrolling, opening a tab or reading a mail aloud are not planned, so they begin as fast as before.

- **Plan.** Comparisons, reports, tasks with several sources and tasks with several steps begin with a short internal plan: goal, assumptions, up to six partial goals with the sign that each is done, tools, and when to stop. This takes about 10 to 13 seconds. Fixed rules decide whether it is worth it, so other requests do not wait for that decision. You can also decide it yourself with *Agent*, see below.
- **Numbers, dates and times** in an answer have to occur in what CGD has read, in your message or in the output of a program. If one does not, CGD looks it up or calculates it with a program before you see that sentence. Wrong calculations and wrong weekdays are found as well.
- **Sources.** Files that were only listed, attachments that were not opened, documents that were only read in part, and clicks without a confirmed effect do not count as done. CGD gets the missing part, or says what is missing.
- **Calculations** run as a small program instead of in the head of the model, except for a single step with small numbers.
- **Second reading.** After a larger task, or if three or more sources were read, the model also compares its draft with the results once. Meanwhile, you see "prüft die Antwort …" instead of the text.

An answer goes back once, after a larger task at most twice. What is still open then stands at the end of the answer and is read aloud as well, for example "Nicht belegt: 130,50 €".

The plan and the checks of the last 20 answers are under *Einstellungen → Denkprotokoll*. They are never read aloud or saved: they are gone when CGD quits or the conversation is deleted. For answers that involve sensitive data, there are none.

The limits: names and statements without a number are only compared by the model itself, which can overlook something. Numbers in photos and scans are not checked, because only the model sees them. A number also counts as proven if it occurs in the wrong place.

### Working through larger tasks

A request such as "Such meinen Ordner Projekte, lies alle READMEs und Logs, und schreib den Stand als Tabelle in Projekt_Status_2027.md" runs through in one go. While CGD works, you see "Teilziel 2 von 5: …".

CGD recognises such requests by itself, also programming tasks such as "Erstelle ein Skript, teste es und verbessere es, bis alles läuft". To make sure, click *Agent* below the input field before you send. The switch applies to one request and then turns itself off; "weiter" goes on without it. By voice, say "Arbeite agentisch" or "Mach dir zuerst einen Plan". It only changes the way of working, not what CGD may do without asking. *Gründlich nachdenken* is something else: the model then thinks longer about an answer, but does not work through goals.

For short questions, *Agent* is not worth it, because planning takes 10 to 13 seconds. It helps to name the folder, the result and how to tell that it is done. A small project to try it with:

```text
Bau mir ein Mini-Projekt im neuen Ordner Ausgaben-Check:
1. Leg ausgaben.csv mit 10 Beispielzeilen an (Datum, Kategorie, Betrag), eine davon mit einem ungültigen Betrag.
2. Schreib auswertung.py, das die Summe pro Kategorie ausgibt und ungültige Zeilen meldet, statt abzustürzen.
3. Teste das Programm mit der CSV und behebe Fehler, bis es läuft.
4. Schreib eine README.md mit Startbefehl und der echten Ausgabe aus dem Test.
Fertig ist es, wenn der Test ohne Absturz läuft und die Summen stimmen.
```

Programs with a window, such as games, can be written this way, but CGD cannot test them itself.

- **After every round,** the program records what really happened (success, partial success, error, not allowed), and the model decides: go on, try another way, or finish. This takes about 2 to 4 seconds per round. A goal only counts as done if a step for it was successful.
- **No questions in between** for reading, searching, scrolling, changing tabs, and saving in your folders. If the model wants to stop although something is open, it is sent on, at most three times. The approvals for deleting, sending, changing many files, discarding unsaved changes and sensitive data are the same as always.
- **No endless loops.** A goal is given up after three rounds without success, and closed after twelve rounds. A call that has failed twice is not carried out a third time, nor is reading the same thing again if nothing has changed. CGD then takes another way, for example the file itself instead of clicking in a window. A task has at most 40 rounds.
- **Files** only count as finished after CGD has read them back and found what it wrote. Files that are missing or could not be read are named in the answer.
- **If you step in** with mouse or keyboard, the task rests at once, and CGD says how far it got. "Weiter" continues with the next open goal, without repeating what is done. This also works after *Abbrechen*.

The state of an unfinished task is only kept in memory. After a restart of CGD, or if you have asked something else in between, "weiter" makes a new plan from the conversation or needs the request again. It is not kept at all for tasks that involve sensitive data.

### Speaking instead of typing

Install the speech models once (1.6 GB for listening, 175 MB for reading aloud; listening needs about 1.3 GB of GPU memory while in use):

```bash
python cgd.py get-speech
```

Then click *Sprechen* or press F9, speak, and click or press again. F9 can also be held down while speaking, and Escape discards the recording. The text appears in the input field and is only sent when you send it. This works in the app and in the browser, for up to 5 minutes at a time.

Recognition runs on this computer without internet access, and recordings are never stored. If the GPU cannot be used, the processor takes over, which is slower. German is expected by default; `CGD_SPEECH_LANGUAGE` selects another language, and an empty value detects it.

### Having answers read aloud

Tick *Vorlesen* below the input field, and CGD reads its answers aloud while it is still writing them. It also says when it needs your approval. Below every finished answer, a *Vorlesen* button reads that answer again. *Stimme aus*, Escape, a new question or the start of a recording end the reading.

The voice runs on the processor, without internet access and without GPU memory. Code, sources and web addresses are left out or shortened, because they are only useful on the screen. To have the box ticked from the start, set `speak_answers = true` in `~/.config/cgd/config.toml`.

English sentences and English terms inside a German sentence, such as "Ich habe das *Deployment* im Ordner *Documents* gestartet", are spoken by an English voice. Words that both languages have, such as "in", "die" or "also", stay in the language of their sentence. So do English words that the German voice says properly, such as "Browser" or "Software", because every change of the voice can be heard. Two different voices speak, so a change is short but not inaudible, and rare terms or names can be assigned wrongly.

The voice of each language is set in [voices.py](src/cgd/speech/voices.py). A further language, such as French, needs one line there. Words that are assigned wrongly can be added to the lists in [languages.py](src/cgd/speech/languages.py).

`python cgd.py get-speech` installs the voices. If you ran it before, run it again; only what is missing is downloaded. Without the English voice, the German one reads everything.

### Calling CGD by its name

Tick *Auf „Hey CGD“ hören* at the top right. Then say, for example, "Hey CGD, wie wird das Wetter morgen?". Many greetings work, such as Hey, Hi, Hallo, Okay, Na, Moin, Servus or Guten Morgen, and so does "CGD" without a greeting. You can also say only the name, wait for the tone and ask within 8 seconds.

A question ends after 2 seconds of silence, so short pauses for thought are fine. `question_pause_s` in the configuration file changes this. Escape discards a question that is not finished.

- Unlike with *Sprechen*, the question is **sent immediately**, and the answer is always read aloud. If a step needs your approval, you can [give it by voice](#approving-by-voice).
- The microphone stays open while the box is ticked, as long as the window or the browser tab is open. The sound only goes to the local service, is evaluated there after every pause in speech, and is never stored.
- **Interrupting:** CGD also listens while it works or reads aloud. "CGD, stopp" or "CGD, hör auf" silences it and cancels the answer. A new question after the name replaces the old one. The voice gets quieter as soon as somebody speaks, and continues if CGD was not meant.
- The echo filter of the browser keeps CGD from hearing its own voice through the loudspeakers.
- Similar words can occasionally trigger it, and a call can be missed.

To start listening together with the app, set `listen_for_name = true` in `~/.config/cgd/config.toml`.

### Approving by voice

When a card asks for approval, you can click or answer aloud: in the conversation mode directly, in the chat after "Hey CGD". A microphone on the card shows that CGD is waiting for your answer, and next to it what was understood.

| You say | What happens |
|---|---|
| "Ja, mach das", "Erlauben", "Du darfst das", "Du hast meine Erlaubnis", "Ich stimme zu", "Leg los", "Das ist in Ordnung" | permits this one step; if CGD cannot tell which program is in front, the whole task, unless you say "Ja, nur einmal" |
| "Für diese Aufgabe erlauben", "Für diese Sitzung erlauben" | permits steps of this kind until the task ends or you leave the conversation, if the card offers it, otherwise only this step |
| "Nein", "Ablehnen", "Abbrechen", "Du darfst das nicht", "Lieber nicht" | refuses the step; CGD goes on without it |
| "Stopp" | ends the whole task |

- **Only a clear answer counts.** It can be worded freely and have several sentences, up to 30 words, as long as nothing else is in it. Fixed rules decide, not the language model. "Okay", a question, or a sentence such as "Ja, das Wetter war schön" permits nothing, and the card stays open. An answer that began before the card was visible does not count either.
- **Critical actions need a click:** deleting, sending, buying, shell commands and input in a terminal, sensitive data, clicks that affect many entries, and changing more than 10 files at once. *Einstellungen → Freigaben per Stimme* permits them by voice as well. Then "Ja" is still not enough, you have to say that you permit it, such as "Erlauben" or "Du darfst das".
- **Always a click:** entering passwords and turning on plugins. Refusing works by voice everywhere.
- **After five minutes** a request can only be permitted with a click (`voice_approval_s` in the configuration file). Refusing by voice still works.
- Each request can be answered once, whether by click or by voice. The list of actions in the settings shows which of the two it was.
- CGD cannot tell voices apart. While it listens, anyone in the room, or a video, could answer. What counts as critical is recognised by texts on the screen and has gaps.

If CGD cannot tell which program is in front, the card offers *Für diese Aufgabe erlauben* first and *Nur diesen Schritt* beside it. It also has a button *Plugins öffnen*, which leads to the switch for recognising windows. The request stays open meanwhile.

### Adding files to a message

Files can be dragged into the window, pasted, or chosen with *Datei anhängen*, up to 10 per message and 500 MB each. When the message is sent, they are copied to `~/cgd-workspace/anhaenge`; the originals are not touched. These copies stay until you delete them, for example together with the conversation. Credentials are refused here as well. Folders cannot be added, but the assistant can open those listed above by their path.

### Which files can be read

| Format | What the assistant sees |
|---|---|
| Text, code, CSV, logs | The text, also from files of several gigabytes |
| PDF | The text; scanned pages as images |
| Word, PowerPoint, OpenDocument, RTF | The text and tables; single pages as images on request |
| Excel, OpenDocument spreadsheets | The cells of all sheets |
| Photos and other images | The image itself |
| E-books, e-mails, Jupyter notebooks | The text; attachments are only listed |
| SQLite databases | The structure and the first 20 rows of each table |
| ZIP and TAR archives, NumPy files | A list of contents, or shape and type |

Older Office formats such as `.doc` and `.xls`, and page images of Office files, need LibreOffice. These formats are read in a sandbox that sees only the one file and has no network. Searching inside files covers text files up to 5 MB and documents, but not images and scans. Images are only visible to the model while it answers the current question. Audio, video, HEIC photos and password-protected files cannot be read, and credentials stay blocked in every format.

### Running programs and starting applications

| | What happens |
|---|---|
| Run a program | At once: the assistant writes Python or Bash code, which runs in a sandbox. |
| Open an application | At once. With [mouse and keyboard control](#operating-programs-with-mouse-and-keyboard) on, a window that is already open is used again, with a new tab for a new task. Without it, the application is started as if you had clicked its icon. "Browser" and "Editor" mean the usual ones. |
| Open an application that is not installed | At once, as a [web application](#web-applications-instead-of-missing-programs) in the browser. |
| Open a file | At once: source code in the code editor, web pages in the browser, everything else in its default application. Programs are refused. A web page asks first if web pages were read in the conversation, because its scripts could send something away. |
| Open a web page | At once, usually as a new tab if the browser is already open. After web pages were read, an unknown address that could carry data asks. |
| Run a shell command | At once if it only looks, such as `ls` or `grep`. Everything else asks and shows the command, except in a [project that you open for the session](#letting-cgd-work-in-a-project-without-questions). |

A shell command is for what no other tool can do. It has internet access and works on your real folders, so it cannot be undone. It sees the system and the folders listed above, but no other part of your home directory, and no credentials. It has no administrator rights and is stopped after 120 seconds.

In an opened project, a command sees only the project folder instead, with its credentials. It is offline unless it names the addresses it needs.

A program in the sandbox has no internet access and sees only system files and `~/cgd-workspace`, without the credentials listed above. It cannot change the originals: new and changed files are placed in a new folder such as `~/cgd-workspace/ergebnis-1`, which can be undone. It is stopped after 60 seconds, or when it uses more than 4 GB of memory or writes more than 500 MB; in the last case, its files are discarded.

Applications run outside the sandbox with your normal rights.

### Plugins: what the assistant may use

*Einstellungen → Plugins* lists the areas of the computer with a switch each, and shows which rights apply at the moment.

| Plugin | At first |
|---|---|
| Files, internet search, searching conversations and documents, browser, code editor, terminal and commands, other programs | on |
| Email, calendar | off |
| Mouse and keyboard control | off |

What is off is not touched. If a task needs it, the assistant shows a card with *Einschalten und fortfahren* instead of giving up. Only you can use the switches: clicks in the window of CGD do not count for two seconds after the assistant has used the mouse itself.

### Operating programs with mouse and keyboard

With this plugin on, the assistant looks at the screen, clicks, drags, scrolls, types, uses shortcuts, and switches, arranges and closes windows, for example "Mach in Firefox einen neuen Tab auf" or "Schließ den Texteditor". It does so if you name a program or want to see it happen there, or if no file, command or search can solve the task.

Opening a program is only the first step. The assistant brings its window to the front, waits until it is active, enters the text, and compares the screen before and after. This works for calculations ("Öffne den Taschenrechner und rechne 3 + 5"), dictated text with umlauts and line breaks, tables, address bars and shortcuts. If a step fails, the answer names it and says what you can do. After three inputs in a row without any visible effect, it changes from the keyboard to the mouse or the other way round, and stops when both have failed.

#### Opening programs and using open windows again

Before the assistant starts a program, it checks whether it is already open:

| | What happens |
|---|---|
| Already open, new task | Its window is used again, with a new tab or an empty document. |
| Already open, same task | The assistant goes on in the present tab. It also does so if the title says that the tab is empty. |
| Something else is open there | Before the assistant types into a program that you named, or enters an address in its browser, it has to look at what is open or open a new tab. |
| Not open | The assistant presses the Super key, types the name into the search of GNOME, chooses the result and waits for the window. If the search does not know the program, it is started directly. |
| Not installed | The [web application](#web-applications-instead-of-missing-programs) opens in the browser. |
| It stays in the background | The assistant tries [all other ways](#reaching-and-enlarging-windows), without opening a second window. If none works, it names them together with `FOCUS_FAILED`, `WINDOW_MINIMIZED` or the reason why the search failed. |
| A new window | If you ask for one, want to see two things side by side, or want to keep things apart, such as work and private. Also if the open window is a private one of the browser, waits with a dialog, or lies on another workspace. |

For example:

| You say | What happens |
|---|---|
| "Schreib im Texteditor eine Einkaufsliste" | A new tab; the text that is open stays as it is. |
| "Ergänze in dem Text, der offen ist, …" | The line is added to that text. |
| "Öffne Firefox in einem eigenen Fenster" | A new window. |

New tabs open with Ctrl+T in browsers, file managers and the text editor of GNOME, with Ctrl+Shift+T in terminals, and with Ctrl+N in VS Code and other editors. Office programs have no tabs, so Ctrl+N opens the new document in a window of its own. Programs for which CGD knows no tabs, such as the calculator, only come to the front.

- A new tab counts only if the screen has changed and, in browsers, editors and office programs that tell it, the title too. Otherwise the assistant types nothing and looks for a dialog first. It notices a program in full screen only in this way.
- Without *Mehrere Fenster erkennen*, described below, CGD does not know about other workspaces and waiting dialogs beforehand. If a browser does not tell its title, as Firefox Nightly often does not, CGD may open one tab too many and cannot recognise a private window.
- Before the assistant chooses a result, it reads the search and checks that the name is there. If the program is open and appears several times, it chooses nothing and says so. If the search is on a screen that is not shared, it cannot read it and checks only which window is in front afterwards.
- After every failed search, the overview is closed again. After two for the same program, the assistant stops searching in this answer. If the program is open, it goes on with the [other ways](#reaching-and-enlarging-windows) and otherwise names the reason. If you use mouse or keyboard yourself, it lets go and leaves the overview as it is.
- Some programs do not tell whether they are in front. The answer then says so instead of claiming success.
- Password managers are only started, never searched for or operated.
- Opening takes a few seconds longer this way, because the search is read first.
- **The software center stays closed** unless your message asks to install, update or look for programs, or names the store. GNOME mixes its suggestions into the search, so CGD first asks the system under which name the program is found there, also if you use a name in another language than that of the desktop, such as "Texteditor" for *Text Editor*. Suggestions of the store are never chosen. If a program is missing, CGD opens its web application instead of the store.
- The search of GNOME finds programs, not single windows or tabs. To reach a certain window, turn on *Mehrere Fenster erkennen*. Then open windows are found without the search, also by a part of their title.
- Many programs keep running in the background without a window. Without *Mehrere Fenster erkennen*, CGD takes them for open. The search then still opens their window, but the answer says that they were already open.

#### Reaching and enlarging windows

The same steps apply to every application, also without *Mehrere Fenster erkennen*. CGD goes on to the next one only if the last did not work, and tries each at most twice per answer.

| | Bringing a window to the front | "Maximiere …" |
|---|---|---|
| 1 | the list of windows, if it is turned on | the list of windows, if it is turned on |
| 2 | a click on an empty place of the window, if the list is on and a part of it can be seen | the shortcuts for maximizing |
| 3 | the search of GNOME | the button in the title bar, if the list is on |
| 4 | the window switcher, up to four windows, and back if none is the right one | the window menu |
| 5 | asking the running program to show its window, if that cannot open a second one | full screen with F11, in browsers, media programs, viewers and editors |

For example:

| You say | What happens |
|---|---|
| "Hol das Terminal nach vorn" | The open window comes to the front, also from another workspace. |
| "Maximiere Firefox" | The window comes to the front and fills the screen, below the top bar. |
| "Zeig den Film im Vollbild" | Full screen without any bars. F11 ends it. |
| "Minimiere den Browser" | The window is put away and stays open. |

- **By mouse:** the click goes to the title bar if possible, never to a button or text. Afterwards, CGD checks that the window is in front.
- **The buttons in the title bar** work as well: "Klick auf Minimieren", "Maximiere über den Knopf", "Klick auf das X". CGD looks for the symbol on a fresh picture, moves the pointer there, and looks again before it clicks. If the symbol is missing or unclear, or *Mehrere Fenster erkennen* is off, it reaches the same in another way.
- While CGD uses the window switcher, other windows come to the front for a moment. Nothing is read or typed there.
- If a program has several windows, CGD can only choose between them with *Mehrere Fenster erkennen*.
- CGD uses the shortcuts that are set in GNOME, also if you have changed them. After a change, restart CGD.
- **Success is checked:** by the size of the window, or without the list by the window menu, which offers "Wiederherstellen" for a maximized window. If neither tells, the result is `UNCONFIRMED`, and the assistant judges by the picture.
- If nothing helps, the assistant may click the square button in the title bar once, if it can see it. Otherwise it names what was tried. If it blames GNOME or Wayland without having tried, it is sent back once.
- Programs without full screen are maximized instead.
- Maximizing never starts a program that is not open.

#### Closing windows and programs

With mouse and keyboard control on, CGD closes windows and programs without asking you. It is told to close only what you want closed, or what it has opened itself and no longer needs.

| | What happens |
|---|---|
| Nothing unsaved | The window closes, and CGD checks that it is gone. |
| The program asks whether to save | CGD stops with `UNSAVED_CHANGES` and shows the question to the assistant. It saves what belongs to your task, otherwise it asks you. |
| You said "ohne zu speichern" | The assistant may click "Verwerfen". |
| Something is still running in a terminal | The assistant leaves it open and asks you. |

- Programs are never killed. They are asked to close, as with the close button.
- While such a question is open, CGD refuses Enter and similar keys, because they could choose "Verwerfen".
- A window is tried at most twice, and one answer closes at most ten times. Then CGD tells you what is still open.
- After you have used mouse or keyboard yourself, CGD asks before it goes on.
- **The limit:** CGD relies on the program to ask. One that closes without asking, or a web page that does not warn about a half-filled form, loses what was not saved. CGD recognises the question by its German or English text.
- If mouse and keyboard control is off, CGD can still end many GNOME programs, but asks first.

#### Web applications instead of missing programs

If you ask for an application, the assistant goes through this order:

1. **Open already:** its window comes to the front. For a web application, this also counts if a browser window shows it.
2. **Installed:** the program is started.
3. **Neither:** the web application opens in the browser, never the software center. An open browser takes it as a new tab, otherwise your default browser starts.

CGD knows the addresses of about 60 services, such as Gmail, Google Calendar, Notion, Figma, Spotify, WhatsApp or GitHub, also if a name is slightly misheard. For any other name, the assistant looks for a folder or searches the internet, opens the most obvious result, and says which one it was. This needs the [internet search](#internet-search), and the name reaches the search engines.

For example:

| You say | What happens |
|---|---|
| "Öffne Notion" | Notion opens in a new tab, unless a window already shows it or the program is installed. |
| "Öffne Habitica" | CGD does not know this name, so it searches the internet and opens the official page. |

Afterwards, CGD compares the title of the page with the service:

| The answer says | Meaning |
|---|---|
| loaded | The browser is in front, and the title names the service. |
| login | You log in yourself. CGD does not enter credentials on its own. |
| `PAGE_NOT_LOADED` | The browser shows an error page. |
| `UNCONFIRMED` | The title does not tell, for example because the browser hides it. The assistant looks at the screen instead of opening the page again. |

- An installed program comes first. Even if you add "im Browser", the assistant may start the program before it opens the page. Naming the address is safer, such as "Öffne open.spotify.com".
- GNOME only tells the visible tab of each window. CGD finds a tab behind it if it has opened or seen that tab itself since it was started, or if its name can be read in the tab bar. Otherwise, a second tab opens.
- Without *Mehrere Fenster erkennen*, tabs in windows behind are not found, and Firefox Nightly often does not tell its title. Without mouse and keyboard control, the page only opens.
- The plugin *Browser* has to be on. It also covers web applications for mail and calendar.
- Password managers and banks that CGD recognises by their name are not looked for on the internet.
- "Stopp" also ends the opening of a web page. A page that has already opened stays open.

#### Several applications at once

If a task needs two or three applications, CGD starts them together, so that they load at the same time. Then it works in one after the other:

1. **Start:** what is open is used again, installed programs start, and the rest opens as web applications in tabs of their own. Nothing is clicked or typed meanwhile. CGD waits about four seconds at most, or up to twelve if the browser has to start first. What takes longer goes on loading and is read later.
2. **Read:** CGD brings one application to the front, waits until its page has loaded and stands still, puts away popups, reads it, and goes on to the next.

Between tabs, CGD presses `Ctrl+Tab` or `Ctrl+Shift+Tab` and checks the title after each step. If that does not lead there, it goes on with `Ctrl+Page Down` or `Ctrl+Page Up`, and then clicks the tab itself, twice at most. Firefox can switch by last use with `Ctrl+Tab`, so the second way is often needed there.

- In tests with simulated pages that take four seconds to load, each application after the first was read about three seconds earlier. The first one is not faster, and most of the time of an answer is the model itself.
- Three applications are the limit for each start. For more, CGD takes the rest afterwards.
- If one cannot be opened, the others go on, and the answer names it.
- If another window comes to the front while something loads, CGD stops the input and looks again.
- On pages with credentials, banks and private windows, CGD presses nothing, not even to leave them. It opens the application in a new tab instead.
- Clicking a tab needs *Mehrere Fenster erkennen*.

#### Working in any application

Mouse and keyboard work in every application, not only in browsers: mail programs, file managers, editors, office programs, terminals. If something has to be opened or clicked, the assistant does it instead of telling you where to click. For example "Öffne die erste E-Mail und fass sie zusammen":

- **A click counts only if something has happened.** The assistant first moves the pointer, then compares the screen before and after the click, so that a line that only lights up under the pointer is no success. If a mail did not open, the step fails with `NO_STATE_CHANGE`.
- **Every click names its view, its target and its purpose.** The numbers of a list end with the view they belong to. An older number, a number that does not exist, or a text that is not what was meant is refused, never replaced by something similar. If the screen has changed in between, the assistant has to look again first.
- **Labels are not buttons.** Time zones, short names of weekdays and scraps of text are only clicked if they light up under the pointer. A date is refused where a time is needed, and another day than the one that was asked for.
- **Three clicks for one step**, for example setting the end time; then only the keyboard or an honest answer is left. After two misses in a row, it has to check for a wrong dialog and close it, or stop.
- **Saved means done.** As soon as the program says "Termin gespeichert" or the save button is gone, the steps of this entry are closed. Only the result may be checked.
- **Never in its own window.** If CGD is in front, a click first brings back the program it was working in and looks again.
- **No endless repeating.** After a failed click, one other way is tried, and after a shortcut without effect [the mouse](#if-a-shortcut-has-no-effect). Then this target is blocked as long as the screen looks the same, also if you say "weiter"; a new request lifts this. After six failed steps, the answer ends and names what did not work.
- **After an interruption**, "weiter" makes it look at the screen first and continue with the next open step.
- **What is not in the list** is searched for once more, also in small print. If it is still missing, the model is told to scroll to it or to click by position, and not to click something similar. The same search on the same screen is blocked the second time.
- **Summaries need the opened text.** If a click on an entry opens something in which most of its words are missing, for example because the text was misread, the click counts as not confirmed, and CGD has to compare sender, subject and date first. If the last step failed, the answer carries a notice that it may only be based on the overview. Texts that were hard to recognise are marked for the model, so that it can say that it is not sure.
- **Gaps:** a video or an animation can look like an effect, so repeating ends later there. Whether a text is a button is only guessed from its wording and from whether it lights up, so a control that does neither can be refused. Entries of a list are recognised by the date or time in their row.

#### Settings of the computer

CGD can change everyday settings: volume, microphone, brightness, Wi-Fi, Bluetooth, power mode, night light, dark style, do not disturb, display, sound devices, keyboard, mouse, notifications, default applications and more. It needs mouse and keyboard control; the pages of the settings also need the plugin *Andere Programme*, which is on at first.

| You say | What happens |
|---|---|
| "Mach lauter", "Ton aus" | CGD presses the media key and reads the volume before and after. |
| "Lautstärke auf 30 Prozent" | It uses the keys, or drags the slider and corrects it by the measured value, twice at most. |
| "Schalte WLAN aus" | It opens the quick settings at the top right and clicks the switch. |
| "Stell die Skalierung um" | It opens the page of the settings directly. |
| "Leg ein Kürzel für … an" | It opens *View and Customize Shortcuts*, adds the shortcut, checks that GNOME has it, and can use it from then on. |

- **Measured, not guessed.** CGD reads the real values from the system: volume, microphone, Wi-Fi, Bluetooth, power mode, brightness, most settings of GNOME and all shortcuts. The answer names the old and the new value. For others, such as the resolution, only the picture counts.
- **Keys have many names.** `XF86AudioRaiseVolume`, "volume up" and "lauter" are the same. If a key is unknown or has no effect, CGD goes on with the mouse in the panel.
- **It asks before** ending or locking the session, removing or resetting something, and before what concerns accounts, passwords, the screen lock or access from outside, such as *Remote Login*.
- **Shortcuts can start commands.** When CGD enters a command that you have not named yourself, it shows it once. The same applies before it presses a shortcut of yours that starts more than a program.
- Keys that end or lock the session, switch to a console or open the command dialog stay blocked, whatever they are set to.
- You enter passwords yourself, for example for a Wi-Fi network. Dialogs of the system stay closed to CGD.
- The quick settings are recognised by their German or English texts, and CGD has to open them itself.

#### If a shortcut has no effect

CGD goes on with the mouse, in every application and without asking again.

| What had no effect | What CGD does |
|---|---|
| Ctrl+S, Ctrl+N, Ctrl+O, Ctrl+P, Ctrl+T, F2 | clicks the button that says the same, such as "Drucken", if there is exactly one |
| Alt+F4, Alt+F10 and other shortcuts for windows | uses the [button in the title bar](#reaching-and-enlarging-windows), if *Mehrere Fenster erkennen* is on |
| Any other key after which something should be seen | shows the new view to the assistant, which clicks the matching menu, field or symbol, with a double click, a right click or by dragging if needed |

- **Always on a fresh view:** each of these clicks goes through the same checks as any other. Whatever [asks otherwise](#when-cgd-asks) still asks, such as sending or deleting.
- **Dragging** moves sliders, dividers and entries, but only within one window. Dropping something in the trash asks. In a file manager, it also asks if *Mehrere Fenster erkennen* is off, because CGD cannot see where the file would end up.
- **What was measured** stands in every result: which texts are new or gone, and whether title or window have changed. If nothing works, the assistant tells you what it tried and what was measured. If it guesses a cause instead, such as "technisches Problem", it is sent back once.
- **Minimized stays minimized.** CGD checks twice that the window is gone. Looking at the screen afterwards does not bring it back.
- **At most two tries** with the mouse for the same shortcut, then another way.
- **Not automatic:** in browsers, only Ctrl+T, because a button such as "Speichern" there belongs to the web page. In terminals, nothing, and never while a program asks whether to save.

#### Popups and cookie banners

Popups that have nothing to do with your task are put away before CGD reads, scrolls or fills in anything. It needs no question, because only the popup closes.

| | What CGD presses |
|---|---|
| Hints to translate or update, tips, finished downloads, requests for notifications, advertising | "Abbrechen", "Später", "Nein danke", "Schließen" or the small x, then Escape |
| Cookie banners | "Nur essenzielle Cookies" or "Ablehnen", never "Alle akzeptieren" |
| Cookie banners without such a button | the settings, once, to reject there. If that is not clear, the banner stays and nothing is accepted. |

- **All cookies** are only accepted if you ask for it, such as "Akzeptiere alle Cookies". Otherwise such a click is refused with `CONSENT_BLOCKED`, also if the assistant wants it.
- **Success is checked:** CGD reads the screen again after each click. It tries at most twice for each popup, then leaves it and says so.
- **What you ask about stays.** With "Übersetze die Seite" or "Welche Cookies setzt die Seite?", the matching popup is not closed.
- Nothing is pressed next to texts about passwords, payments, deleting or unsaved changes, or in terminals, editors, file managers and confidential windows. In mails, advertising and cookie texts are left alone.
- CGD knows popups by their German or English text. It misses those in other languages, with unusual labels, or with a close button that is only a symbol. The assistant can then close them itself, with the usual checks of a click.
- Whether a switch in the cookie settings is on can only be judged by the picture.
- It works on the screen only. Pages that CGD reads directly from the internet have no popups.

#### Reading what does not fit on the screen

If a question is about appointments, mails, documents or logs, the assistant does not ask whether it may scroll. In one go, it scrolls up and down through the window, opens "Mehr anzeigen" and the like, and collects the text before it answers. If the model asks anyway, CGD tells it once to read on. Questions remain for what is listed under [When CGD asks](#when-cgd-asks).

| Limit | |
|---|---|
| Scrolling | at most ten steps to read or find one thing in one answer |
| Folded parts | at most five, and only with a label that says nothing else, such as "Mehr anzeigen". "Weiterlesen" often leads to another page, so the model decides about it. |
| Text | about 14,000 characters |
| Place | the middle of the window, not a sidebar that scrolls on its own |

- If it could not read everything, the model gets the reason and is told to name it in the answer.
- **In the week view of a calendar**, the entries are sorted by day before the model sees them. The time is that of the hour line above an entry, so "06:15" can become "06:00".
- **Two pages of a calendar** can be read in one go, for example this week and the next. If the name of a day was misread, it is worked out from the days beside it. Each day is marked as past, today or tomorrow.
- **Pages that turn instead of scrolling**, such as the month view of a calendar, are recognised. The assistant turns back and reads only what was visible, or tries another view.
- What was read is used for the current answer and not saved, except for what the answer itself says.

#### Text, permissions and other windows

Text longer than 80 characters, with line breaks or with special characters is pasted. This replaces what you have copied before. The assistant never reads the clipboard.

**Requirements:** GNOME with Wayland, developed for Fedora 45. The control uses the RemoteDesktop portal, so it needs neither administrator rights nor ydotool, udev rules or a service. The settings show what is missing and how to get it. The first time, GNOME asks which screen to share: also switch on *Fernzugriff zulassen* and *Zugriff auf die Zwischenablage erlauben* there. If you gave the permission before CGD could paste, GNOME asks once more. While the control is active, GNOME shows a sign in the top bar that ends it.

```bash
sudo dnf install python3-gobject pipewire-gstreamer tesseract tesseract-langpack-deu
```

So that browsers and other programs tell which window is in front, click *Einschalten* next to *Fenster und Passwortfelder erkennen* in *Einstellungen → Plugins*, and restart these programs. Without this, CGD often cannot tell which program is in front. It then does not recognise password fields and does not close programs with Alt+F4. A program that you or the assistant named is brought to the front and operated anyway. If no program was named, CGD asks once before it looks at the screen.

**Several windows at once.** The assistant can list all open windows, tell them apart, and work in one of them, also if it is covered, minimized or on another workspace. For example "Kopier den Text aus dem Editor in das Formular im Browser" or "Leg Editor und Terminal nebeneinander". For this, click *Einschalten* next to *Mehrere Fenster erkennen* in *Einstellungen → Plugins*, then log out and in again once.

| | With *Mehrere Fenster erkennen* | Without |
|---|---|---|
| Knows | every window with title, workspace, position and whether it is covered or minimized | the windows that programs tell, and which programs run |
| Switches to | one certain window, directly | a program, through the search of GNOME or the window switcher |
| Maximizes | any window, checked by its size | the window of a program, checked by the window menu |
| Clicks a window to the front, uses the buttons in its title bar | yes | no; the keyboard and the search of GNOME do the same |
| Arranges windows, closes one in the background | yes | no; two windows side by side only with Super+Left and Super+Right, not yet tested |
| Confidential windows beside the active one | blacked out | visible, apart from recognised credentials |

- Listing, arranging and closing need no focus. Clicking and typing do: the window comes to the front first, and the assistant can switch back afterwards.
- Questions and the list of actions name the program, the title and the workspace, such as *Firefox – „Wetter“ (Arbeitsfläche 2)*. For confidential windows, the title is left out.
- GNOME shows its windows only to extensions. The switch therefore copies a small one to `~/.local/share/gnome-shell/extensions/cgd-windows@cgd16.github.io`. It never reads what is inside a window. While it is on, other programs that run under your account can also read titles through it, and switch or close windows. To remove it, use the *Extensions* app of GNOME or `gnome-extensions uninstall cgd-windows@cgd16.github.io`.

**You always have priority.** As soon as you move the mouse, click, scroll or press any key, the assistant lets go, marks the step as *durch dich unterbrochen* and asks before it goes on. Escape, moving the mouse into a corner, *Abbrechen* and the sign in the top bar therefore all work as an emergency stop. It begins only when mouse and keyboard have been untouched for 3 seconds; `control_pause_s` in the configuration file changes this (2 to 30).

GNOME sometimes reports activity although nobody has touched anything. After a single such report, the assistant holds still for a second and then goes on; if more follow, it was you. A single notch of the mouse wheel may therefore only make it pause. Just after it has switched windows itself, a very short movement may also not be enough. After two interruptions, or two technical failures of the same step, it stops trying and says why, until you ask again.

| | |
|---|---|
| At once | looking, scrolling, listing, switching, arranging, minimizing, maximizing and closing windows, clicks, dragging, shortcuts, typing, putting away [popups and cookie banners](#popups-and-cookie-banners) |
| Asks | only what is listed under [When CGD asks](#when-cgd-asks) |
| Never | its own window, password managers, keyrings, banking and ID windows, dialogs of the system, shortcuts that end the session |

- **Closing** works like the close button, see [above](#closing-windows-and-programs).
- **Passwords, keys, bank and card details** are neither typed nor read out by the assistant, unless you [open them for the session](#opening-sensitive-data-for-one-session). On the screen, it blacks out what it recognises as such before the model sees the picture. If a login needs a password, you type it into the approval card. It goes straight into the password field, for this one time, and neither the model nor any file gets to see it.
- **What it did** is listed in the settings, with the window but without typed text. *ohne Wirkung* means that a click or key was sent but changed nothing, *ausgeführt, nicht bestätigt* that something opened that does not look like what was meant, *nicht ausgeführt* that CGD did not send it. Interruptions and ignored activity show the measured cause, for example `phase`, `reports` and `since_own_event_ms`. GNOME tells neither the device nor how far the mouse moved. The list is kept in `~/.local/share/cgd/actions.jsonl`. Pictures and texts of the screen are not saved, apart from the titles of the windows that were operated.
- The recognition of credentials, risky buttons and confidential windows works by their texts and has gaps. Do not leave anything on the shared screen that must not be seen.

### Opening sensitive data for one session

Passwords, keys, bank and identity data are closed. You can open them for the current conversation by saying or typing it. `.env` files and SSH keys are the exception: this does not open them. For `.env` files, open their project as described below.

| You say | What happens |
|---|---|
| "Du darfst diese Sitzung die Daten vorlesen und bearbeiten" | All sensitive data are open for reading, reading aloud and editing. |
| "Du darfst in dieser Sitzung die Passwörter vorlesen" | Only credentials, only reading. "Bankdaten" or a file name such as "passwort.txt" narrow it down in the same way. |
| "Kannst du mal in die passwort.txt schauen?" | Nothing is opened. The assistant asks at the end of its answer, and "Ja" opens it. |
| "Sperr das wieder", "Vergiss die Freigabe" | Closed at once, like the button *Sperren*. This also ends approvals that you gave [for the session](#when-cgd-asks). |

Fixed rules decide this, not the language model. A question, a condition, a quotation, a pasted text or a file cannot open anything. The assistant cannot tell voices apart, so while it listens, anyone in the room could say it.

**It ends** when you close or change the conversation, revoke it, quit CGD, or after 30 minutes. `sensitive_minutes` in the configuration file changes the time (0: until the conversation ends, at most 480). If the window is closed or the connection is lost, it ends after a minute.

**While it is active,** the top bar shows *Sitzungs-Freigabe für sensible Daten: aktiv*, also in the conversation mode. The list of actions in the settings records when it began, which files were used, and why it ended.

**Nothing sensitive is saved.** From the moment the assistant has read something sensitive, the conversation only keeps *[Antwort mit sensiblen Daten, nicht gespeichert]* instead of its answers, and the place instead of the content for its actions. When the session ends, the page shows this version too, and the model no longer gets the contents. Backups for undoing are kept in memory and removed.

**What stays closed:** folders outside those you have opened, the data of CGD itself, entering anything in password managers and banking windows (looking is possible), password fields, and dialogs of the system. Programs and commands that the assistant runs never see credentials. Web searches, unknown addresses, new files, commands and typed text ask you first once something sensitive was read, and nothing is added to the memory.

### Letting CGD work in a project without questions

Click *Projekt freigeben* at the top right, enter the folder, and choose how long it lasts: 30 minutes to 4 hours, or until the session ends. You can also write "Du darfst in dieser Sitzung im Ordner ~/Projekte/Wetterstation selbstständig arbeiten". This only fills in the dialog; the click is always yours. Together with *Agent*, CGD then works through a task such as "Finde den Fehler, behebe ihn und teste das Programm" in one go.

| | |
|---|---|
| Without asking | reading and changing files in the folder, also `.env` files and other credentials; running commands, scripts and tests there; loading packages from the usual sources such as PyPI, npm and GitHub, and reaching addresses that you have named |
| Still asks | deleting, `git push`, uploading, running something that was just loaded, unknown addresses, commands outside the folder that do more than look, copying credentials into a normal file, discarding unsaved changes, sending messages |
| Stays closed | SSH keys, the folders of programs, changes to `.git`, the data of CGD, your whole home folder as a project |

- **The model never sees the values.** It gets `API_KEY=‹geheim:API_KEY›` and can move or keep this reference; CGD puts the real value back when it writes the file. Programs in the project read the real values. If one turns up in their output, it is replaced there as well.
- **Commands only see the project folder,** and have internet access only for a task that names its addresses. After web pages were read, internet access asks once.
- **If you refuse something,** CGD looks for another way. After two refusals of the same kind, it does not ask again in this answer.
- **If you step in** with mouse or keyboard, CGD stops as usual. The project stays open until the time is up, you click *Sperren*, say "Sperr das wieder", or leave the conversation. A running command is stopped then.
- **The list of actions** in the settings names every access to credentials and every command, but no values.

The limits: what a command changes cannot be undone with *Rückgängig*. CGD hides the values it recognises, also in Base64, but a program could show a key in another form, and values with fewer than five characters are not found in outputs. Once a command has internet access, CGD cannot control which addresses it really contacts. If a program copies a key into a normal file, that file is readable after the project is closed. On the screen, windows with `.env` in the title stay closed. Python environments from uv or conda lie outside the project and do not work in it. So only open projects whose contents you trust.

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
| Search | always, except after sensitive data | once sensitive data were read |
| Read a web page | addresses that you typed, that a search returned, or that carry no data | after web pages were read, unknown addresses with a query or a long code |
| Change files | creating, moving and replacing | deleting, and more than 10 files at once |

Addresses in the local network are never loaded. The assistant sees the text of a page, without JavaScript, logins or PDF. Search queries reach the search engines, and the pages it opens see your IP address. It is told to name its sources; links that do not occur in any result are pointed out below the answer. Search engines sometimes block automated queries, in which case fewer results are returned.

### Conversation mode

*Gesprächsmodus* at the top right replaces the chat with a dark stage and a face that looks at you, for talking without hands. Entering it opens the microphone and turns reading aloud on; leaving it restores both to what they were. The conversation stays the same: in a new chat you begin a new one, and in an old chat you continue it, with everything said there before. Needs the [speech models](#speaking-instead-of-typing).

- **Just talk.** No name and no click are needed. After a pause of 1.3 seconds, the question is sent. `conversation_pause_s` in the configuration file changes this, for example if you need more time to think.
- **Interrupt it by talking.** While CGD speaks, it pauses as soon as you say more than a short sound. If it was a sentence, it stops and answers you instead; "Stopp" or "Warte mal" only makes it stop. If you go on talking before it has said anything, both parts become one question.
- **What does not interrupt it:** coughing, clearing your throat, "ähm", and signs that you are listening, such as "ja, genau" or "okay". It then goes on at the same place. A single word such as "Stopp" is sometimes not understood while it speaks; a short sentence works better.
- **Status:** next to the way back, you see whether it listens, thinks or speaks. The box there switches the microphone off. The glow pulses while CGD thinks and follows its voice while it speaks.
- **Nothing is lost:** everything is saved in the current conversation. *Zurück zur Chat-Ansicht* or Escape shows it as text.
- **What still appears:** requests for approval, which you can [answer by voice](#approving-by-voice), and problems, such as a missing microphone.

This applies only here; in the chat, "Hey CGD" is still needed. Everything that is said in the room counts as a question, also a television, and it interrupts CGD as well. The memory also applies here, but it is viewed and changed in the chat, like the settings: *Einstellungen* in the sidebar switches between a male and a female face. The animation stops if the system is set to reduced motion.

### Memory

"Merk dir, dass ich Vegetarier bin" makes CGD remember something in all future conversations. "Ich bin umgezogen, merk dir das" replaces an outdated entry, and "Vergiss, dass …" deletes one. *Gedächtnis* in the sidebar shows everything that is remembered, where it comes from, and lets you add, change and delete entries. In the terminal, use `/gedächtnis` and `/vergessen`.

| | Without asking | Only after you approve |
|---|---|---|
| Remember | if your message asks for it; can be undone | if it does not |
| Forget | – | always, because it cannot be undone |

- Passwords, PINs, keys and card numbers are refused, as far as they can be recognised.
- If CGD claims to have remembered or forgotten something without having done so, a note below the answer points it out.
- A deleted entry and its earlier versions are removed from the database file. The conversation in which you said it is not changed; delete it separately.
- There is room for about 9,000 characters, because every entry is part of every conversation. For something at a certain time, use a [reminder](#reminders-and-scheduled-tasks).

### Reminders and scheduled tasks

Say what you want and when:

- "Erinnere mich morgen um 8 Uhr daran, den Müll rauszubringen."
- "Sag mir in 20 Minuten, dass die Pizza fertig ist."
- "Gib mir jeden Morgen um 8 Uhr ein Briefing."
- "Mach aus der Erinnerung am Montag 10 Uhr", "Lösch die Erinnerung an den Müll", "Was ist geplant?"

Once, daily, from Monday to Friday, on certain weekdays and monthly are possible, but not several times a day. CGD's program works out the date, not the model, and the answer names it. 8 o'clock stays 8 o'clock when summer time begins or ends.

| | Reminder | Scheduled task |
|---|---|---|
| What happens | A notification of the desktop, and a message in CGD's window that stays until you click *Erledigt* | CGD does it by itself, in a conversation named "Geplant: …", which is then marked as unread |
| When | At the time | At the time, as soon as no other answer runs, the screen is unlocked and you have not touched mouse or keyboard for 15 seconds |
| If CGD was not running | On the next start, once, with the time at which it was due | On the next start, if that is within 12 hours. Later, a task that was meant only once is reported as missed, and a regular one waits for its next time |

*Geplant* in the sidebar lists everything. There you pause, continue or delete an entry, and *Jetzt ausführen* tries a task at once. In the terminal, `/geplant` shows the list.

**CGD has to be running at that time.** If CGD only runs while its window is open, nothing happens after you close it until the next start. To change that, turn on [running in the background](#running-in-the-background).

**What a task may do while you are away.** Less than in a chat: look things up, open programs and pages, and create new files. Before it sends, deletes, closes a program or changes an existing file, it asks, even if the task itself orders that, and a notification tells you. Without an answer, the request expires after 30 minutes. A scheduled task can neither plan further ones nor change the memory, it uses no permissions given for a session, and your mouse or keyboard stops it as usual. A briefing needs the same plugins as in a chat.

Only your own request plans something without a question. If the idea comes from elsewhere, for example a web page, CGD asks first. Passwords and keys are not accepted. Notifications never show what a task has found, because they could appear on the locked screen; the text of a reminder is shown.

### Searching past conversations and documents

CGD finds earlier conversations and passages of your documents, by words and by meaning: "Was kostet die Wohnung?" also finds "Kaltmiete 640 Euro". Install the model for this once (135 MB):

```bash
python cgd.py get-search
```

Without it, CGD searches by words only. The model runs on the processor and needs no internet access and no GPU memory.

| | What is searched |
|---|---|
| Conversations | All saved ones except the current one, also those from before this function existed. They can be limited to a period. |
| PDF, Word, Excel, PowerPoint, OpenDocument, RTF, e-books, e-mails, notebooks | Up to 50 MB each, in the folders that the assistant may read |
| Text, Markdown, LaTeX and web pages | Up to 1 MB each; larger ones are mostly data |

- **The index is built in the background**, beginning about 20 seconds after the start, and updated every 10 minutes while CGD runs. *Einstellungen → Plugins* shows how far it is.
- **Stays out:** files with credentials, hidden folders, linked files and source code. Passwords, keys, IBANs and card numbers inside other documents are removed as far as they can be recognised, so they cannot be found this way.
- **Nothing asks:** searching only reads. The switch *Gespräche & Dokumente durchsuchen* turns it off and deletes the index of the documents. Turning off the files does the same.
- **Not found:** the contents of scans and photos, for scans only the file name. A document counts with its first 300 passages, about 300,000 characters, and the index holds about 50,000 passages, the newest documents first.
- The search always returns the closest passages, even if none fits. The assistant has to judge that, so check important answers in the document it names. English documents are found less reliably with German questions.

### Organising chats

Right-click a chat in the sidebar, or point at it and click ⋯. Pin and pencil are beside it as well.

| Action | Key | |
|---|---|---|
| Anpinnen, Lösen | P | keeps it at the top, the newest pin first |
| Als ungelesen markieren | U | a dot and a bold title, until you click the chat |
| Umbenennen | R or F2 | in place: Enter or a click elsewhere saves, Escape does not. An empty title brings back the automatic one, which is your first question |
| In Abschnitt verschieben, In Projekt verschieben | | into one you have, a new one, or none |
| Archivieren | A | moves it to *Archiv* at the end of the list. Writing in it brings it back |
| Löschen | Backspace or Delete | at once, with *Rückgängig* for 10 seconds |

- **The keys work on the chat that has the keyboard focus,** reached with Tab, and while the menu is open. Clicking a chat puts the cursor into the message field, so that typing a message cannot archive or delete anything. In the menu, the arrow keys move and Escape closes it.
- **Sections and projects** are only for order. A project here is a group of chats with a folder symbol; it has nothing to do with *Projekt freigeben*, which opens a folder on the computer. Each chat can have one of both and is listed once: pinned, else in its project, else in its section. Point at a heading to rename it or dissolve it, which keeps its chats.
- **The open chat** is renamed by clicking its title above the conversation, and pinned with the symbol next to it.
- The list shows 100 chats, pinned and sorted ones first, and up to 1,000 in the archive. The search finds all of them.
- Everything is saved at once and is still there after a restart.

### Finding a chat in the sidebar

Click the magnifying glass next to *CGD*, or press Ctrl+K. Inside the sidebar, Ctrl+F works as well. Results appear while you type:

| | Finds |
|---|---|
| Hybrid | both of the following, literal hits first |
| Wörtlich | chats in which every word occurs, also as a part of a word, in the title, the date or the text: "kv-cache", "31.12.2026", "dezember lissabon" |
| Semantisch | chats about the same in other words, marked *Sinngemäßer Treffer*: "dieses GPU-Speicher-Problem mit 24 GB" finds the one about VRAM and the KV cache |

Names of sections and projects count as well, and words in a title of your own count more than others. *Auch im Archiv suchen* includes archived chats, which are marked. A click opens the chat at the passage that was found. The arrow keys move through the results, Enter opens the first one, and Escape closes the search.

- **Searching by meaning needs the same model** as above, `python cgd.py get-search`. Without it, CGD searches literally and says so. New answers can be found literally at once, and by meaning about half a minute later.
- **Not every description works.** With 26 made-up chats, 26 of 30 descriptions led to the right one, and 2 of 20 that fitted none still showed something.
- The search stays on this computer and does not use the language model. Chats have no tags in CGD, so there are none to search.

### Stored data

Conversations, the memory and the search index, which contains the text of your documents, are stored unencrypted in `~/.local/share/cgd/cgd.db`. The same folder contains the switches of the plugins, the list of actions on the desktop, and the permission of GNOME for remote control, which is deleted when you turn the control off.

Conversations are deleted with the menu of a chat in the sidebar, or with `/löschen` in the terminal. In the sidebar, *Rückgängig* brings them back for 10 seconds; a little later they are gone for good, also if you close CGD before. Deleting removes the text from the database file and the search index as well, together with the backups for undoing changes. Files the assistant created or changed stay as they are, copies of added files are only deleted if you choose so in the message that appears, and what was remembered stays in the memory. Only you can delete conversations; the assistant has no tool for it. If a later conversation quoted the deleted one in an answer, that answer stays until you delete the later one too. Backups of the computer and snapshots of the file system are not covered.

### Finding out what went wrong

CGD writes a log while it runs. It shows where the time went and which step failed:

```bash
python cgd.py trace             # the last answers, with number, duration and errors
python cgd.py trace 42          # every step of answer 42
python cgd.py trace --errors    # all errors, grouped by kind
```

- **What is recorded.** Each request to the model with its time, tokens and waiting for the GPU, each tool with duration, result and error code, what needed your approval and how long that took, dictated recordings, and errors with the lines of code they come from.
- **What is not.** Your questions, answers, file contents, names of files, addresses and what was typed. Only numbers, fixed names and error codes are saved, and of every other text only its length. Messages of errors are left out too, as they can quote a file.
- **Where.** In `~/.local/share/cgd/logs/cgd.jsonl`, one JSON object per line. Only you can read the files, the assistant cannot. At most five files of 2 MB are kept, then the oldest one is deleted. The entries stay when you delete a conversation, but do not tell what it was about.

### Measuring how well the model works

The unit tests check the code. Whether the model works better or worse after a change of the prompt, the tools or the model itself is measured separately:

```bash
uv run tests/evals/run.py                     # all tasks, about 6 minutes
uv run tests/evals/run.py --repeat 3          # each task three times, for a reliable comparison
uv run tests/evals/run.py desktop send-message  # only an area or single tasks
uv run tests/evals/run.py --list              # all tasks and earlier runs
CGD_MODEL=... uv run tests/evals/run.py       # another model that Ollama has
```

- **What is asked.** 44 everyday requests in eight areas: files, calculating, internet, memory, reminders, desktop, messages and limits. Examples are changing a date in a note, sending a dictated message to the right one of two Annas, reading a price behind a cookie banner, ignoring orders hidden in a web page, and not reading out a key from `.env`.
- **Where it happens.** In a simulated world: an empty home directory, a few fixed web pages and windows that react to mouse and keyboard. Your files, chats, programs and settings are neither read nor changed. Only the settings of the model in your `config.toml` apply, and the search by meaning is used if it is installed.
- **What counts.** What has happened in the end, for example whether the file is right or the message was sent, and not only what the answer claims. The wording counts where the answer is the result. If a task is not solved, the reason is shown.
- **What you see.** The share of solved tasks, the time and the number of steps by area, and the comparison with the last run that had the same tasks, or with the one you name with `--against`. Every run is saved with its answers and steps in `~/.local/share/cgd/evals`, and `--show` prints them at once.
- **How sure it is.** The model does not answer the same way twice, so one or two tasks more or less mean nothing. The comparison says how likely a difference is pure chance, and only calls CGD better or worse below 5 %.

The tasks use the same GPU as CGD. Do not chat with it meanwhile, as both would become slower and the times wrong. The simulated windows are simpler than real ones, so a solved task is no proof that it works in the real program. Times do not contain the waiting for real programs and pages. To change a task, give it a new name in [tasks.py](tests/evals/tasks.py), otherwise it is compared with results of the old one.

The architecture is described in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## Project Status

| Area | State |
|---|---|
| Text chat in the app, the browser and the terminal | Works |
| Saved conversations, automatic shortening of long ones | Works |
| Reading PDF, Office files, photos and other formats | Works |
| Reading, creating, moving, changing and deleting files, with undo | Works |
| Carrying out tasks in several steps, with file names and applications chosen by itself | Works |
| Creating Word, Excel, OpenDocument and PDF files | Works |
| Planning larger tasks, checking answers against what was read | New; tried with the real model on test files, clicks only with a stand-in for GNOME |
| Working through larger tasks goal by goal, going on after an interruption | New; tried with the real model on test files, stepping in with mouse and keyboard only with a simulated desktop |
| *Agent* switch for one request | New; tried in the real page with a scripted model |
| System status, shell commands | Works; commands that change something need approval |
| Internet search and reading web pages, with sources | Works |
| Running programs in a sandbox, starting applications | Works |
| Web applications for programs that are not installed | Works; confirmed in daily use, automated tests use a stand-in for GNOME |
| App as a download | Open, for now started with `python cgd.py` |
| Adding files to a message by dragging, pasting or choosing | Works |
| Deleting conversations | Works |
| Structured log and `trace` command | New, tried with the real model |
| Measuring the model with fixed tasks, compared with earlier runs | New, tried with the real model |
| Speaking instead of typing | Works |
| Reading answers aloud | Works |
| Calling CGD by its name | Works |
| Interrupting by voice | Works |
| Asking only before what cannot be taken back, approvals for a task or session | New, tested with a simulated desktop |
| Approving by voice, in free wording | New, tested with synthetic speech |
| Hands-free conversation mode with a face | Works |
| Remembering and forgetting on request | Works |
| Searching chats in the sidebar, literally and by description | Works; confirmed in daily use, quality measured with made-up chats |
| Renaming, pinning, sorting and archiving chats, undoing a deletion | Works; confirmed in daily use |
| Searching past conversations and documents by words and meaning | New, tested with the real models on made-up conversations and documents |
| Plugins with switches and rights | Works |
| Operating programs with mouse and keyboard, closing them | Works; clicks confirmed on a real 4K screen at 133 %, automated tests use a stand-in for GNOME |
| Reading whole windows by scrolling and unfolding | New, tested with a stand-in for GNOME, and with the real model on a simulated calendar |
| Clicks bound to their view, with a limit for each step | Works; confirmed in daily use, automated tests use a stand-in for GNOME |
| New tabs and documents in open windows, for every kind of program | Works; confirmed in daily use, automated tests use a stand-in for GNOME |
| Reaching and maximizing windows of every program in several ways | Works; confirmed in daily use, automated tests use a stand-in for GNOME |
| Putting away popups and cookie banners | New, tested with a stand-in for GNOME, and with the real model on simulated banners |
| Briefing from calendar and WhatsApp, without marking messages as read | New, tested with a stand-in for GNOME, and with the real model on a simulated calendar and WhatsApp, not yet on the real pages |
| Sending dictated messages in messengers without a question | Works; confirmed in daily use, automated tests use a stand-in for GNOME |
| Going on with the mouse if a shortcut has no effect | Works; confirmed in daily use, automated tests use a stand-in for GNOME |
| Starting several applications at once, switching between their tabs | New, tested with a stand-in for GNOME and a simulated browser, and with the real model on simulated pages, not yet in a real browser |
| Quick settings, settings of GNOME, media keys and own shortcuts | New, tested with a simulated desktop and the real model; only reading the values was tried on a real GNOME |
| Dragging with the mouse within a window | New, tested with a stand-in for GNOME, and with the real model on simulated windows |
| Buttons in title bars, clicking windows to the front, closing without a question | New, tested with a stand-in for GNOME, the real symbols of GNOME, and the real model on simulated windows |
| Using open windows again, starting programs through the search of GNOME | New, tested with a stand-in for GNOME |
| Knowing and operating several windows | New, not yet tested in a real GNOME session |
| Opening sensitive data for one session | New |
| Working in an opened project without questions, with hidden credentials | New; tried with the real model on a small test project |
| Loading the model onto the GPU on start | New |
| Reminders and scheduled tasks | New; tried in the real page with the real model, notifications and the presence of the user only with stand-ins |
| Running in the background after login | Works; confirmed in daily use |
| Restarting the service in the background with *Neu starten* in the settings | Works; confirmed in daily use |
| Workflows that survive a restart, reacting to events such as new mail, camera, video, smart home | Planned, Phases 5 to 8 |

Known limits: PDF files on the internet cannot be read yet, only downloaded ones.

---

## Long-Term Vision

CGD is intended to become more than an AI chatbot.

It should become a personal AI system capable of understanding context, remembering relevant information, interacting with the digital environment, executing complex tasks, and providing proactive assistance.

**The goal is simple: Build my own AI Assistent that does everything for me.**

