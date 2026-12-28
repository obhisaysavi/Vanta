"""Isolated specialist sub-agent runtime for Vanta Deep Research."""
from core.research.subagents.roles import RoleSpec, get_role_spec
from core.research.subagents.runner import SharedDedupeGuard, run_specialist_subagent

__all__ = [
    "RoleSpec",
    "get_role_spec",
    "SharedDedupeGuard",
    "run_specialist_subagent",
]
