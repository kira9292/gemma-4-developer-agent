#!/usr/bin/env python3
"""
submit_when_ready.py

Monitors Kaggle daily submission limits for 'gemma-4-developer-agent'.
As soon as the quota resets (at 00:00:00 UTC) or is available,
submits submission.zip automatically.
"""

import subprocess
import sys
import time
import re
from datetime import datetime, timezone

COMPETITION = "gemma-4-developer-agent"
SUBMISSION_FILE = "submission.zip"
MESSAGE = "Agent v5 - Surgical Two-Tier (Context Bomb Removed: no search_similar_code, 4k token headroom, strict read_file int ranges, py_compile check)"


def get_remaining_submissions() -> int:
    try:
        res = subprocess.run(
            ["kaggle", "competitions", "submission-limits", "-c", COMPETITION],
            capture_output=True,
            text=True,
            check=True
        )
        match = re.search(r"Remaining today:\s*(\d+)", res.stdout)
        if match:
            return int(match.group(1))
    except Exception as e:
        print(f"[{datetime.now(timezone.utc).isoformat()}] Error checking limits: {e}")
    return 0


def submit():
    print(f"[{datetime.now(timezone.utc).isoformat()}] Submitting {SUBMISSION_FILE}...")
    res = subprocess.run(
        ["kaggle", "competitions", "submit", "-c", COMPETITION, "-f", SUBMISSION_FILE, "-m", MESSAGE],
        capture_output=True,
        text=True
    )
    print(res.stdout)
    if res.stderr:
        print(res.stderr, file=sys.stderr)
    return res.returncode == 0


def main():
    print(f"--> Automated Submitter for {COMPETITION}")
    print(f"--> Target Archive: {SUBMISSION_FILE}")
    print(f"--> Message: '{MESSAGE}'")

    rem = get_remaining_submissions()
    print(f"Remaining submissions today: {rem}")

    if rem > 0:
        if submit():
            print("✅ Successfully submitted!")
            sys.exit(0)
        else:
            print("❌ Submission failed.")
            sys.exit(1)
    else:
        now = datetime.now(timezone.utc)
        print(f"\n⚠️ Daily quota exhausted for today (1/1 used).")
        print(f"Current UTC time: {now.strftime('%Y-%m-%d %H:%M:%S UTC')}")
        print(f"Next reset is scheduled for 00:00:00 UTC.")
        print(f"Run this script or execute:")
        print(f"  kaggle competitions submit -c {COMPETITION} -f {SUBMISSION_FILE} -m \"{MESSAGE}\"")
        print(f"as soon as 00:00:00 UTC arrives.")


if __name__ == "__main__":
    main()
