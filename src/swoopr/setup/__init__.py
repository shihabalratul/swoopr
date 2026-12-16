"""Seamless setup: capabilities, plan/apply engine. Called by the CLI now, the GUI later."""

from swoopr.setup.core import (
    Action,
    Capability,
    Ctx,
    NullUI,
    Result,
    RunResult,
    Status,
    apply,
    detect_desktop,
    plan,
    registry,
    status_all,
)
from swoopr.setup.flow import default_choices, run_setup, set_permission

__all__ = [
    "default_choices", "run_setup", "set_permission",
    "Action", "Capability", "Ctx", "NullUI", "Result", "RunResult", "Status", "apply",
    "detect_desktop", "plan", "registry", "status_all",
]
