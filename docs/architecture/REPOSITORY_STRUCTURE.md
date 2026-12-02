# Repository Structure

```text
ADB/
├── .env.example                 # Root environment variable template
├── .gitignore                   # Git ignore rules for Python, Node, env, and datasets
├── README.md                    # Project overview and quick start
├── frontend/                    # React + TypeScript + Vite + Tailwind CSS app
│   ├── .env.example             # Frontend environment variable template
│   ├── eslint.config.js         # ESLint configuration
│   ├── index.html               # HTML entry point
│   ├── package.json             # Node dependencies and npm scripts
│   ├── tsconfig.json            # TypeScript project references
│   ├── tsconfig.app.json        # Strict TypeScript config for src/
│   ├── tsconfig.node.json       # TypeScript config for Vite config
│   ├── vite.config.ts           # Vite + Vitest + Tailwind configuration
│   └── src/
│       ├── App.tsx              # Root UI component with backend health check
│       ├── App.test.tsx         # Baseline Vitest component test
│       ├── index.css            # Tailwind CSS import
│       ├── main.tsx             # React DOM mount
│       └── test/setup.ts        # Vitest DOM matcher setup
├── backend/                     # Python + FastAPI backend
│   ├── .env.example             # Backend environment variable template
│   ├── pyproject.toml           # PEP 621 project metadata, Ruff, Mypy, Pytest config
│   ├── app/
│   │   ├── main.py              # FastAPI app factory and lifespan
│   │   ├── api/health.py        # Health check router and Pydantic response
│   │   ├── core/config.py       # Pydantic Settings loader
│   │   ├── core/logging.py      # Structured JSON/text logging setup
│   │   ├── database/            # SQLAlchemy & Alembic (Phase 1+)
│   │   ├── llm/                 # OpenRouter & Ollama clients (Phase 1+)
│   │   ├── workflows/           # LangGraph orchestration (Phase 1+)
│   │   ├── validators/          # Dataset validation logic (Phase 1+)
│   │   ├── benchmarking/        # Evaluation & scoring (Phase 1+)
│   │   ├── services/            # Business logic services (Phase 1+)
│   │   ├── storage/             # Local filesystem storage adapter (Phase 1+)
│   │   └── agents/              # Eight agent packages (placeholders in Phase 0)
│   │       ├── planner/
│   │       ├── researcher/
│   │       ├── synthesizer/
│   │       ├── curator/
│   │       ├── validator/
│   │       ├── reviewer/
│   │       ├── benchmarker/
│   │       └── exporter/
│   ├── worker/                  # Background worker package (Phase 1+)
│   └── tests/test_health.py     # Automated API and config tests
├── dataset_templates/           # Reusable dataset blueprints (Phase 1+)
├── prompts/                     # Versioned prompt templates (Phase 1+)
├── schemas/                     # Dataset JSON schemas (Phase 1+)
├── projects/                    # Local dataset project storage (gitignored contents)
├── docs/
│   ├── architecture/            # System, stack, structure, guidelines, roadmap
│   └── reports/                 # Phase completion reports
└── scripts/
    ├── setup.sh                 # Environment setup script
    ├── dev.sh                   # Concurrent backend & frontend dev server launcher
    └── verify.sh                # Full lint, typecheck, test, and build verification
```

