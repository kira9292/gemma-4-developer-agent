#!/usr/bin/env python3
"""
submit_when_quota_resets.py

Monitors the UTC clock until the daily Kaggle submission quota resets at 00:00:00 UTC.
Then immediately submits submission.zip to the Google - The Gemma 4 Developer Agent Competition.
"""

import datetime
import time
import sys
import kaggle

COMPETITION = "gemma-4-developer-agent"
ARCHIVE_PATH = "submission.zip"
DESCRIPTION = "Agent v24 - 0.24 Gold Podium Config (Native Gemma 4 Thinking Sampling temp=1.0 top_p=0.95 top_k=64, 3.2KB Operational Contract, Call 12 Edit Deadline)"


def get_seconds_until_midnight_utc():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    midnight_utc = (now_utc + datetime.timedelta(days=1)).replace(
        hour=0, minute=0, second=5, microsecond=0
    )
    diff = (midnight_utc - now_utc).total_seconds()
    return max(0, diff)


def main():
    api = kaggle.KaggleApi()
    api.authenticate()

    wait_seconds = get_seconds_until_midnight_utc()
    print(f"Current UTC time: {datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"Waiting {wait_seconds:.1f} seconds until midnight UTC (00:00:05 UTC)...")

    if wait_seconds > 0:
        time.sleep(wait_seconds)

    print(f"Target time reached: {datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"Submitting {ARCHIVE_PATH} to {COMPETITION}...")

    max_retries = 12
    for attempt in range(1, max_retries + 1):
        try:
            res = api.competition_submit(ARCHIVE_PATH, DESCRIPTION, COMPETITION)
            print(f"✅ Successfully submitted on attempt {attempt}!")
            print(f"Kaggle response: {res}")
            return
        except Exception as e:
            print(f"Attempt {attempt}/{max_retries} failed: {e}")
            if attempt < max_retries:
                print("Retrying in 20 seconds...")
                time.sleep(20)

    print("❌ Failed to submit after max retries.")
    sys.exit(1)


if __name__ == "__main__":
    main()
