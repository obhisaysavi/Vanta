"""Automated Deep Research Eval Suite (20-question benchmark + LLM-as-judge)."""
from evals.judge import EvalCase, EvalResult, load_eval_dataset, score_deterministic, evaluate_with_judge

__all__ = [
    "EvalCase",
    "EvalResult",
    "load_eval_dataset",
    "score_deterministic",
    "evaluate_with_judge",
]
