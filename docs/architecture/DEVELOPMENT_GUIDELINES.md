# Development Guidelines

## 1. Python Standards

- **Type Annotations:** All functions, methods, and module boundaries must include explicit type annotations. `mypy` is configured in `strict = true` mode.
- **API Contracts:** Use Pydantic v2 `BaseModel` schemas for all request and response payloads.
- **Linting & Formatting:** Use `ruff check` and `ruff format` before committing.
- **Configuration & Secrets:** Load all configuration via `app/core/config.py` (`pydantic-settings`) and environment variables. Never commit `.env` files or API keys.
- **No Hardcoded Models:** Never hardcode LLM model identifiers in source code; read them from configuration or project settings.
- **Logging:** Use `app.core.logging.get_logger(__name__)`. Logs default to structured JSON in `LOG_FORMAT=json` or readable text in `LOG_FORMAT=text`.

## 2. Frontend Standards

- **TypeScript Strict Mode:** `strict`, `noUnusedLocals`, and `noUnusedParameters` are enabled in `tsconfig.app.json`.
- **Linting:** Run `npm run lint` in `frontend/` to verify ESLint rules.
- **Testing:** Keep frontend and backend independently testable. Write component and unit tests with Vitest and React Testing Library.

## 3. Architecture & Git Discipline

- Maintain clear separation between API routes, orchestration workflows, agents, domain services, and storage.
- Avoid adding unnecessary dependencies.
- Document architectural decisions in `docs/architecture/` before implementing major subsystems.
- Commit and push cleanly at the end of each verified phase.

