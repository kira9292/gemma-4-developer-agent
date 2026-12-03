#!/usr/bin/env python3
import time, datetime
from kaggle.api.kaggle_api_extended import KaggleApi

COMPETITION  = "gemma-4-developer-agent"
ZIP_PATH     = "/Users/zoro008/PycharmProjects/kaggle2/submission.zip"
MESSAGE      = "Agent v39: SequentialAgent solver+verifier | T=1.0 top_k=64 tb=2048 keep=true | solver 3.4KB no-submit | verifier 2.7KB fresh-ctx ADK-inject | 28calls/8min/240s | 22-rule compliant"
PENDING_REF  = "58902784"
POLL         = 60

api = KaggleApi()
api.authenticate()

def ts():
    return datetime.datetime.utcnow().strftime("%H:%M:%S")

print(f"[{ts()}] Monitoring {PENDING_REF} — will submit v39 when it completes...")

while True:
    subs = api.competition_submissions(COMPETITION)
    target = next((s for s in subs if str(s.ref) == PENDING_REF), None)
    status = str(target.status) if target else "NOT_FOUND"
    print(f"[{ts()}] {PENDING_REF} → {status}")

    if any(x in status for x in ("COMPLETE", "ERROR", "NOT_FOUND")):
        score = getattr(target, "public_score", "?") if target else "?"
        print(f"[{ts()}] Done! Score: {score}. Submitting v39 now...")
        break

    time.sleep(POLL)

for attempt in range(1, 6):
    try:
        res = api.competition_submit(ZIP_PATH, MESSAGE, COMPETITION)
        print(f"[{ts()}] v39 submitted! Response: {res}")
        break
    except Exception as e:
        print(f"[{ts()}] Attempt {attempt}/5 failed: {e}")
        if attempt < 5:
            time.sleep(30)
