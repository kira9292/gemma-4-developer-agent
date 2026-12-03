#!/usr/bin/env python3
"""
inspect_tasks.py

Explorer utility for tasks.jsonl benchmark dataset.
Allows filtering by repository, instance_id, or search query.
Displays problem statement, hints, reference patches, and test targets.
"""

import argparse
import json
import sys
from pathlib import Path


def load_tasks(filepath: str = "tasks.jsonl"):
    tasks = []
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                tasks.append(json.loads(line))
    return tasks


def main():
    parser = argparse.ArgumentParser(description="Inspect SWE benchmark tasks.")
    parser.add_argument("--repo", type=str, help="Filter by repo name (e.g. fastapi, rich, requests)")
    parser.add_argument("--id", type=str, help="Filter by instance_id (e.g. fastapi_15661)")
    parser.add_argument("--query", type=str, help="Search text in problem_statement")
    parser.add_argument("--limit", type=int, default=5, help="Number of tasks to display (default: 5)")
    parser.add_argument("--show-patch", action="store_true", help="Print reference patch")
    parser.add_argument("--show-tests", action="store_true", help="Print test patch")

    args = parser.parse_args()
    tasks = load_tasks()

    filtered = []
    for t in tasks:
        if args.repo and args.repo.lower() not in t["repo"].lower():
            continue
        if args.id and args.id.lower() not in t["instance_id"].lower():
            continue
        if args.query and args.query.lower() not in t["problem_statement"].lower():
            continue
        filtered.append(t)

    print(f"Found {len(filtered)} matching tasks out of {len(tasks)} total.\n")

    for i, t in enumerate(filtered[: args.limit]):
        print("=" * 80)
        print(f"Task #{i+1} : {t['instance_id']} ({t['repo']})")
        print(f"Base commit : {t['base_commit']}")
        print("-" * 80)
        print("Problem Statement:\n")
        ps = t["problem_statement"]
        print(ps[:1200] + ("\n... [truncated]" if len(ps) > 1200 else ""))
        
        if t.get("hints_text"):
            print("\nHints:")
            print(t["hints_text"][:500])

        if args.show_patch:
            print("\nReference Patch (Gold):")
            print(t.get("patch", "")[:1500])

        if args.show_tests:
            print("\nTest Patch:")
            print(t.get("test_patch", "")[:1500])
        print("=" * 80 + "\n")


if __name__ == "__main__":
    main()
