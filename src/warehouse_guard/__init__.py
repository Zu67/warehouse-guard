"""warehouse-guard: deterministic SQL and CLI guardrails for coding agents."""

from warehouse_guard.engine import evaluate, evaluate_hook
from warehouse_guard.models import Finding, Verdict
from warehouse_guard.policy import Policy, load_policy

__version__ = "0.1.0"

__all__ = [
    "Finding",
    "Policy",
    "Verdict",
    "__version__",
    "evaluate",
    "evaluate_hook",
    "load_policy",
]
