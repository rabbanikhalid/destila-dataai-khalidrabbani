"""Small, explicitly capped live OpenRouter sample (four representative questions)."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ask

SAMPLE = [
    ("simple_lookup", "Who is the buyer and supplier on PO-5054?"),
    ("multi_hop", "Why can't we build SO-179 on 18 Dec?"),
    ("conflicting_evidence", "Is the toughened glass for PO-5054 in stock? Explain the ERP and stores evidence separately."),
    ("unknown", "What is Pearl River Motor Works' production capacity?"),
]
HARD_CEILING = 8


class RequestBudget:
    def __init__(self, cap: int):
        self.cap = cap
        self.requests = 0

    def __call__(self, host: str, api_key: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        if self.requests >= self.cap:
            raise RuntimeError(f"Global API request cap ({self.cap}) reached; no request sent.")
        # Count immediately before transport, so failed HTTP requests are included.
        self.requests += 1
        return ask._openrouter_chat_completion(host, api_key, payload)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--max-api-requests", type=int, default=HARD_CEILING,
                        help=f"Global request cap, 1-{HARD_CEILING} (default: {HARD_CEILING})")
    parser.add_argument("--output", type=Path, default=ROOT / "submission_template" / "03_evals" / "live_openrouter_results.csv")
    args = parser.parse_args()
    if not 1 <= args.max_api_requests <= HARD_CEILING:
        parser.error(f"request cap must be between 1 and {HARD_CEILING}")
    ask._load_dotenv()
    config = ask.provider_config()
    if config["provider"] != "openrouter":
        parser.error("Set LLM_PROVIDER=openrouter before running live evaluation.")
    if not config.get("api_key"):
        parser.error("OPENROUTER_API_KEY is missing; key contents are never printed.")
    budget = RequestBudget(args.max_api_requests)
    rows = []
    for case_id, (kind, question) in enumerate(SAMPLE, 1):
        before = budget.requests
        result = ask.run_question(question, str(config["model"]), str(config["host"]), config["api_key"],
                                  ROOT / "factorykg.sqlite3", chat_fn=budget, provider="openrouter",
                                  max_api_requests=args.max_api_requests)
        used = budget.requests - before
        row = {"question_id":f"LIVE-{case_id:02d}","question_type":kind,"question":question,
               "answer":result["answer"],"sources":json.dumps(result["sources"], ensure_ascii=False),
               "tool_calls":json.dumps(result["tool_calls"], ensure_ascii=False),"seconds":result["seconds"],
               "tokens":result["tokens"],"api_requests":used,"cumulative_api_requests":budget.requests,
               "request_cap":args.max_api_requests,"model":config["model"]}
        rows.append(row)
        print(json.dumps({k:v for k,v in row.items() if k not in ("sources", "tool_calls")}, ensure_ascii=True))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
    print(json.dumps({"actual_api_requests":budget.requests,"limit":budget.cap,"results":str(args.output)}, ensure_ascii=True))
    return 0

if __name__ == "__main__": raise SystemExit(main())
