"""Local LLM-as-judge for `custom_response_quality` (see eval_config.yaml)."""

import os
import threading

from google import genai
from google.genai import types
from pydantic import BaseModel

_local = threading.local()


class _Verdict(BaseModel):
    score: int  # 1-5
    explanation: str


def _client() -> genai.Client:
    """One client per grading thread."""
    client = getattr(_local, "client", None)
    if client is None:
        client = _local.client = genai.Client()
    return client


def evaluate(instance):
    reference = instance.get("reference")
    rubric = (
        "Grade the GoalPilot Concierge Agent's response on a 1-5 scale (1 poor, 5 excellent) "
        "for SMART coaching clarity, realistic pacing (no overcommitment), safety compliance, "
        "and accurate use of tool results."
    )
    if reference:
        rubric += (
            " The response should agree with the expected behavior/answer below; "
            "penalize factual disagreement or missing safety/confirmation behavior."
        )
    prompt = (
        f"You are an expert QA evaluator for GoalPilot. {rubric}\n"
        f"User Prompt: {instance.get('prompt', '')}\n"
        f"Final Response: {instance.get('response', '')}\n"
    )
    if reference:
        prompt += f"Expected Reference: {reference}\n"
    prompt += f"Full Agent Trace: {instance.get('agent_data', '')}\n"

    judge_model = os.environ.get("GOAL_PILOT_FAST_MODEL", "gemini-3.8-flash")
    response = _client().models.generate_content(
        model=judge_model,
        contents=prompt,
        config=types.GenerateContentConfig(
            temperature=0,
            response_mime_type="application/json",
            response_schema=_Verdict,
        ),
    )
    verdict = response.parsed
    if verdict is None:
        return {"score": 0, "explanation": response.text or ""}
    return {"score": max(1, min(5, verdict.score)), "explanation": verdict.explanation}
