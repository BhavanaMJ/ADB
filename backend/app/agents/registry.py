"""Central registry of the eight canonical ADB agents."""

from typing import Any

from app.agents.base import AgentDescriptor, AgentName, BaseAgent
from app.agents.benchmarker.agent import BenchmarkerAgent
from app.agents.curator.agent import CuratorAgent
from app.agents.exporter.agent import ExporterAgent
from app.agents.planner.agent import PlannerAgent
from app.agents.researcher.agent import ResearcherAgent
from app.agents.reviewer.agent import ReviewerAgent
from app.agents.synthesizer.agent import SynthesizerAgent
from app.agents.validator.agent import ValidatorAgent

CANONICAL_AGENT_ORDER: tuple[AgentName, ...] = (
    AgentName.PLANNER,
    AgentName.RESEARCHER,
    AgentName.SYNTHESIZER,
    AgentName.CURATOR,
    AgentName.VALIDATOR,
    AgentName.REVIEWER,
    AgentName.BENCHMARKER,
    AgentName.EXPORTER,
)


def create_agent_registry() -> dict[AgentName, BaseAgent[Any]]:
    """Instantiate all eight canonical agents."""
    agents: list[BaseAgent[Any]] = [
        PlannerAgent(),
        ResearcherAgent(),
        SynthesizerAgent(),
        CuratorAgent(),
        ValidatorAgent(),
        ReviewerAgent(),
        BenchmarkerAgent(),
        ExporterAgent(),
    ]
    return {agent.agent_name: agent for agent in agents}


def list_agent_descriptors() -> list[AgentDescriptor]:
    """Return ordered metadata descriptors for all eight agents."""
    registry = create_agent_registry()
    return [registry[name].descriptor() for name in CANONICAL_AGENT_ORDER]
