"""warehouse-guard: deterministic SQL and CLI guardrails for coding agents."""

from warehouse_guard.engine import evaluate, evaluate_hook
from warehouse_guard.models import Finding, SourceSpan, Verdict
from warehouse_guard.policy import Policy, load_policy

__version__ = "0.1.1"

__all__ = [
    "Finding",
    "Policy",
    "SourceSpan",
    "Verdict",
    "__version__",
    "evaluate",
    "evaluate_hook",
    "load_policy",
]
