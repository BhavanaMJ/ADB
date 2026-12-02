"""Centralized versioned prompt registry."""

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.registries.exceptions import PromptNotFoundError, PromptVariableError


class PromptDefinition(BaseModel):
    """Versioned prompt template loaded from prompts/."""

    name: str
    agent_name: str
    version: str
    description: str
    required_variables: list[str] = Field(default_factory=list)
    system_prompt: str
    user_prompt_template: str


class RenderedPrompt(BaseModel):
    """Rendered prompt pair ready for LLM execution."""

    name: str
    agent_name: str
    version: str
    system_prompt: str
    user_prompt: str


class PromptRegistry:
    """Loads, validates, and renders versioned prompts from the prompts directory."""

    def __init__(self, prompts_dir: Path) -> None:
        self._prompts_dir = prompts_dir.resolve()

    def load_prompt(self, agent_name: str, version: str = "v1") -> PromptDefinition:
        """Load a specific prompt version for an agent."""
        prompt_path = (self._prompts_dir / agent_name / f"{version}.json").resolve()
        try:
            prompt_path.relative_to(self._prompts_dir)
        except ValueError as exc:
            raise PromptNotFoundError(
                f"Invalid prompt path for agent={agent_name!r} version={version!r}"
            ) from exc

        if not prompt_path.is_file():
            raise PromptNotFoundError(
                f"Prompt not found for agent={agent_name!r} version={version!r}"
            )

        raw = json.loads(prompt_path.read_text(encoding="utf-8"))
        return PromptDefinition.model_validate(raw)

    def render(
        self,
        agent_name: str,
        *,
        version: str = "v1",
        variables: dict[str, Any] | None = None,
    ) -> RenderedPrompt:
        """Load and render a prompt, validating that all required variables are provided."""
        definition = self.load_prompt(agent_name, version=version)
        provided = variables or {}
        missing = [var for var in definition.required_variables if var not in provided]
        if missing:
            raise PromptVariableError(
                f"Missing required prompt variables for {agent_name}/{version}: "
                f"{', '.join(missing)}"
            )

        try:
            user_prompt = definition.user_prompt_template.format(**provided)
        except KeyError as exc:
            raise PromptVariableError(
                f"Missing template placeholder {exc} for {agent_name}/{version}"
            ) from exc

        return RenderedPrompt(
            name=definition.name,
            agent_name=definition.agent_name,
            version=definition.version,
            system_prompt=definition.system_prompt,
            user_prompt=user_prompt,
        )

    def list_prompts(self) -> list[PromptDefinition]:
        """Discover all versioned prompt definitions."""
        if not self._prompts_dir.is_dir():
            return []
        items: list[PromptDefinition] = []
        for path in sorted(self._prompts_dir.glob("*/*.json")):
            raw = json.loads(path.read_text(encoding="utf-8"))
            items.append(PromptDefinition.model_validate(raw))
        return items
