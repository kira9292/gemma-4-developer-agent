import time
import datetime
import subprocess
import requests
import json
import os
import sys

TARGET_REF = "57008456"
SUBMISSION_ZIP = "/Users/zoro008/PycharmProjects/kaggle2/submission_v13.zip"
DESCRIPTION = "Agent v13 - Apex Specialist Reactor (Hub-Guided Localization, 16k Token Headroom, 240s/28-Call Budget, Zero-Brace Contract)"
POLL_INTERVAL = 30  # seconds

kaggle_json = os.path.expanduser("~/.kaggle/kaggle.json")
with open(kaggle_json) as f:
    creds = json.load(f)
auth = (creds["username"], creds["key"])
list_url = "https://www.kaggle.com/api/v1/competitions/submissions/list/gemma-4-developer-agent"

def get_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

print(f"[{get_now()}] Auto-Submit Monitor v13 started. Target Ref: {TARGET_REF}", flush=True)

while True:
    now_str = get_now()
    try:
        r = requests.get(list_url, auth=auth, timeout=30)
        if r.status_code == 200:
            subs = r.json()
            target_sub = next((s for s in subs if str(s.get("ref")) == TARGET_REF), None)
            if target_sub:
                status = target_sub.get("status")
                score = target_sub.get("publicScore", "")
                print(f"[{now_str}] Ref {TARGET_REF}: status={status}, publicScore={score}", flush=True)
                
                if status != "pending":
                    print(f"[{now_str}] === SUBMISSION {TARGET_REF} FINISHED with status={status}, score={score}! ===", flush=True)
                    print(f"[{now_str}] Submitting Agent v13...", flush=True)
                    for attempt in range(1, 10):
                        cmd = [
                            "kaggle", "competitions", "submit",
                            "-c", "gemma-4-developer-agent",
                            "-f", SUBMISSION_ZIP,
                            "-m", DESCRIPTION
                        ]
                        print(f"[{now_str}] Executing submit attempt {attempt}/10...", flush=True)
                        res = subprocess.run(cmd, capture_output=True, text=True)
                        print("STDOUT:", res.stdout, flush=True)
                        print("STDERR:", res.stderr, flush=True)
                        if res.returncode == 0 and "400 Client Error" not in res.stderr and "400 Client Error" not in res.stdout:
                            print(f"[{now_str}] Successfully submitted Agent v13!", flush=True)
                            time.sleep(5)
                            subprocess.run(["kaggle", "competitions", "submissions", "-c", "gemma-4-developer-agent"])
                            sys.exit(0)
                        else:
                            print(f"[{now_str}] Submit attempt {attempt} failed. Retrying in 15s...", flush=True)
                            time.sleep(15)
                    sys.exit(1)
            else:
                print(f"[{now_str}] Ref {TARGET_REF} not found in first page of submissions. Retrying direct submission...", flush=True)
                # Attempt direct submit in case it cleared
                cmd = [
                    "kaggle", "competitions", "submit",
                    "-c", "gemma-4-developer-agent",
                    "-f", SUBMISSION_ZIP,
                    "-m", DESCRIPTION
                ]
                res = subprocess.run(cmd, capture_output=True, text=True)
                if res.returncode == 0 and "400 Client Error" not in res.stderr and "400 Client Error" not in res.stdout:
                    print(f"[{now_str}] Direct submit succeeded!", flush=True)
                    sys.exit(0)
        else:
            print(f"[{now_str}] API returned status {r.status_code}", flush=True)
    except Exception as e:
        print(f"[{now_str}] Request exception: {e}", flush=True)

    time.sleep(POLL_INTERVAL)
