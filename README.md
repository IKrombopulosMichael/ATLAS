# ATLAS — Personal AI Environment

ATLAS is an independent personal AI environment that brings together multiple AI providers, persistent memory, model routing, agent workflows, and permission-controlled tools in one application.

The project focuses on provider flexibility, continuity between conversations, transparent tool execution, and user control.

## Features

- **Multiple AI providers** — Connect and use different AI providers through a shared interface.
- **Model discovery and routing** — Discover available models and select them based on configured preferences and capabilities.
- **Conversation history** — Store conversations and messages locally.
- **Persistent memory** — Organize stored information into categories, with support for search and source tracking.
- **Agent workflows** — Execute multi-step tasks through an agent loop and task orchestrator.
- **Tool execution** — Provide tools for file operations, shell commands, web requests, and Python execution.
- **Permission controls** — Apply different permission levels to tool operations, including approval requirements for sensitive actions.
- **Audit logging** — Record tool execution activity.
- **Web interface** — Interact with ATLAS through a React-based frontend.

## Technology Stack

| Component | Technologies |
|---|---|
| Backend | Python, FastAPI |
| Frontend | React, TypeScript, Vite, Tailwind CSS |
| Database | SQLite, FTS5 |
| AI Integration | OpenAI-compatible APIs, Anthropic API |
| Testing | pytest |

## Project Structure

```text
ATLAS/
├── backend/
│   └── atlas/
│       ├── agents/       # Agent workflows and orchestration
│       ├── api/          # REST and WebSocket endpoints
│       ├── core/         # Configuration, database and logging
│       ├── memory/       # Persistent memory and retrieval
│       ├── providers/    # Provider integrations and discovery
│       ├── routing/      # Model selection and routing
│       └── tools/        # Tool registry, permissions and built-ins
├── frontend/             # React application
├── tests/                # Automated tests
├── docs/                 # Project documentation
├── .env.example          # Environment configuration template
└── Start ATLAS.bat       # Startup script
```

## Getting Started

### Requirements

- Python
- Node.js and npm
- Git

### Setup

1. Clone the repository.
2. Create a `.env` file using `.env.example` as a template.
3. Configure the API credentials for your chosen providers.
4. Install the required backend and frontend dependencies.

### Running ATLAS

On Windows, use the provided startup script:

```powershell
.\Start ATLAS.bat
```

ATLAS runs locally with separate backend and frontend services.

## Testing

Run the automated test suite from the project root:

```powershell
.venv/Scripts/python.exe -m pytest tests/ -q
```

The tests cover provider integrations, model routing, memory, tool permissions, agent workflows, and API behaviour. Some provider tests use mocked responses rather than live services.

## Current Limitations

- Tool-calling support varies between providers and individual models.
- Provider availability and capabilities depend on external APIs.
- Anthropic integration is configured separately from automatic model routing.
- Memory retrieval currently uses SQLite FTS5. Embedding-based retrieval and RAG are not yet implemented.
- Some integrations and workflows require further end-to-end testing.

## Development Status

ATLAS is an ongoing independent development project. Its features and architecture continue to evolve as integrations, testing, and functionality are improved.
