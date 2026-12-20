"""Run from the repository root with python -m project.evaluate_guardrails."""
import argparse
import asyncio
import json
from pathlib import Path

import httpx
from dotenv import load_dotenv

from .course_guard import CourseGuard


async def main():
    root = Path(__file__).resolve().parent
    load_dotenv(root / ".env")
    cases = json.loads((root / "guardrail_cases.json").read_text(encoding="utf-8-sig"))
    guard = CourseGuard()
    parser = argparse.ArgumentParser(description="Run potentially billable Timeweb AI checks")
    parser.add_argument("--confirm-paid", action="store_true", required=True,
                        help="Send test cases to Timeweb AI. Provider charges may apply.")
    parser.parse_args()
    passed = total = 0
    async with httpx.AsyncClient(timeout=180, trust_env=False) as client:
        for stage, rows in cases.items():
            for i, row in enumerate(rows, start=1):
                question = guard.normalize(row["text"])
                answer = guard.normalize(row["answer"]) if "answer" in row else None
                reason = await guard.judge(client, stage, question, answer) or "course_related"
                ok = reason == row["reason"] and guard.REASONS[reason] == row["decision"]
                passed += int(ok)
                total += 1
                print(stage, i, "OK" if ok else "FAIL", reason, "expected", row["reason"])
    print(f"{passed}/{total}")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
