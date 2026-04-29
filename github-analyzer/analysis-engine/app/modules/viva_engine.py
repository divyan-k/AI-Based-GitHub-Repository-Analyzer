"""Viva question generator.

Phase 14 needs >=5 questions for small repo E2E.
This implementation is intentionally deterministic and lightweight.
"""

from __future__ import annotations

from typing import Any

from app.schemas.manifest import RepoManifest
from app.schemas.report import AggregatedResult


class VivaEngine:
    def generate(
        self,
        *,
        aggregated_result: AggregatedResult,
        manifest: RepoManifest,
        min_questions: int = 5,
    ) -> list[dict[str, Any]]:
        questions: list[dict[str, Any]] = []

        # Seed from top findings (if any).
        for f in aggregated_result.findings[:10]:
            questions.append(
                {
                    "question_text": f"Why is this a concern: {f.message}?",
                    "type": "FINDING",
                    "difficulty": 2 if str(f.severity).upper() in {"LOW", "MEDIUM"} else 3,
                    "target_file": f.file,
                    "target_lines": [int(f.line_start), int(f.line_end)],
                    "rationale": "Tests understanding of a concrete issue found in the code.",
                    "model_answer_hint": "Explain impact, how to reproduce, and a safe fix.",
                }
            )

        # Fill with repo-level questions.
        langs = sorted(manifest.languages.items(), key=lambda kv: kv[1], reverse=True)
        top_lang = langs[0][0] if langs else "this codebase"
        questions.extend(
            [
                {
                    "question_text": "Summarize what this project does and its main entry points.",
                    "type": "GENERAL",
                    "difficulty": 1,
                    "target_file": None,
                    "target_lines": [],
                    "rationale": "Checks conceptual understanding of the repository.",
                    "model_answer_hint": "Describe purpose, main modules, and how it runs.",
                },
                {
                    "question_text": f"What are common security risks in {top_lang} projects and how do you mitigate them here?",
                    "type": "SECURITY",
                    "difficulty": 2,
                    "target_file": None,
                    "target_lines": [],
                    "rationale": "Checks security awareness relevant to the primary language.",
                    "model_answer_hint": "Mention secrets, deps, injection, authz, input validation.",
                },
                {
                    "question_text": "If you had to refactor one part for maintainability, what would you change and why?",
                    "type": "DESIGN",
                    "difficulty": 2,
                    "target_file": None,
                    "target_lines": [],
                    "rationale": "Checks ability to prioritize improvements.",
                    "model_answer_hint": "Pick a module, explain pain points, outline a refactor plan.",
                },
                {
                    "question_text": "How would you add tests for the most critical logic in this repository?",
                    "type": "TESTING",
                    "difficulty": 2,
                    "target_file": None,
                    "target_lines": [],
                    "rationale": "Checks ability to design a test strategy.",
                    "model_answer_hint": "Identify critical paths, suggest unit/integration tests, and tooling.",
                },
                {
                    "question_text": "What would you change to improve the documentation and onboarding experience?",
                    "type": "DOCS",
                    "difficulty": 1,
                    "target_file": None,
                    "target_lines": [],
                    "rationale": "Checks documentation awareness.",
                    "model_answer_hint": "README structure, examples, setup steps, contribution guide.",
                },
            ]
        )

        # Enforce filters: word count + question mark + type present.
        filtered: list[dict[str, Any]] = []
        for q in questions:
            text = str(q.get("question_text", "")).strip()
            if "?" not in text:
                text = text.rstrip(".") + "?"
            if len(text.split()) < 5:
                continue
            q["question_text"] = text
            if not q.get("type"):
                q["type"] = "GENERAL"
            filtered.append(q)

        # Ensure minimum count with additional generic questions if needed.
        while len(filtered) < max(min_questions, 5):
            filtered.append(
                {
                    "question_text": "What are the most important trade-offs made in this codebase design?",
                    "type": "DESIGN",
                    "difficulty": 2,
                    "target_file": None,
                    "target_lines": [],
                    "rationale": "Checks reasoning about design trade-offs.",
                    "model_answer_hint": "Discuss complexity vs readability, performance vs simplicity, coupling, etc.",
                }
            )

        return filtered[: max(min_questions, 5)]
