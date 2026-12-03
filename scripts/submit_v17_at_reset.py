#!/usr/bin/env python3
"""Wait for the 00:00 UTC Kaggle quota reset, verify the archive fingerprint, then submit Agent v17."""
import datetime, hashlib, subprocess, sys, time

ZIP = "/Users/zoro008/PycharmProjects/kaggle2/submission.zip"
SHA = "d58318f55eb18a0940d63a8f02cb2af8b82f809a09354c0425a3b1d28a151bb5"
MSG = "Agent v17 - v14 (0.18) + ADK {problem_description?} instruction anchor + grader-identical pytest (PYTHONSAFEPATH=1 -p no:anyio)"

now = datetime.datetime.now(datetime.timezone.utc)
target = (now + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=30, microsecond=0)
if now.hour == 0 and now.minute < 30:
    target = now
print(f"now={now:%Y-%m-%d %H:%M:%S} UTC, waiting until {target:%Y-%m-%d %H:%M:%S} UTC", flush=True)
while datetime.datetime.now(datetime.timezone.utc) < target:
    time.sleep(30)

digest = hashlib.sha256(open(ZIP, "rb").read()).hexdigest()
if digest != SHA:
    sys.exit(f"ABORT: submission.zip fingerprint changed ({digest})")

for attempt in range(1, 13):
    r = subprocess.run(["kaggle", "competitions", "submit", "-c", "gemma-4-developer-agent", "-f", ZIP, "-m", MSG],
                       capture_output=True, text=True)
    print(f"attempt {attempt}: rc={r.returncode}\n{r.stdout}\n{r.stderr}", flush=True)
    if r.returncode == 0 and "Successfully" in r.stdout:
        break
    time.sleep(60)
print(subprocess.run("kaggle competitions submissions -c gemma-4-developer-agent | head -n 4",
                     shell=True, capture_output=True, text=True).stdout, flush=True)
