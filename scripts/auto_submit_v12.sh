#!/usr/bin/env bash
set -u

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Starting Auto-Submit Monitor for Agent v12..."

TARGET_REF="57008456"
POLL_INTERVAL=45

while true; do
    TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    OUTPUT=$(kaggle competitions submissions -c gemma-4-developer-agent 2>&1)
    LINE=$(echo "$OUTPUT" | grep "$TARGET_REF" || true)

    if [ -n "$LINE" ]; then
        echo "[$TIMESTAMP] Status: $LINE"
        
        if echo "$LINE" | grep -q "SubmissionStatus.COMPLETE"; then
            echo "[$TIMESTAMP] === Agent v11 ($TARGET_REF) is COMPLETE! ==="
            
            # Print full table header and v11 line
            echo "$OUTPUT" | head -n 3
            
            # Attempt to submit Agent v12 with retry
            SUBMITTED=0
            for i in 1 2 3 4 5; do
                echo "[$TIMESTAMP] Submitting Agent v12 (Attempt $i/5)..."
                if kaggle competitions submit -c gemma-4-developer-agent \
                    -f /Users/zoro008/PycharmProjects/kaggle2/submission_v12.zip \
                    -m "Agent v12 - Contract-First Apex Reactor (Lean 6-Tool Schema, Calibrated 240s/28-Call/8min Budget, Zero ADK Braces, One-Check/One-Repair Rule)"; then
                    echo "[$TIMESTAMP] Successfully submitted Agent v12!"
                    SUBMITTED=1
                    break
                else
                    echo "[$TIMESTAMP] Submission attempt $i failed. Retrying in 15s..."
                    sleep 15
                fi
            done
            
            if [ $SUBMITTED -eq 1 ]; then
                sleep 5
                echo "[$TIMESTAMP] Current Kaggle Submissions:"
                kaggle competitions submissions -c gemma-4-developer-agent | head -n 6
                exit 0
            else
                echo "[$TIMESTAMP] Failed to submit after 5 attempts."
                exit 1
            fi
            
        elif echo "$LINE" | grep -q "SubmissionStatus.ERROR"; then
            echo "[$TIMESTAMP] === Agent v11 ($TARGET_REF) failed with ERROR! ==="
            echo "[$TIMESTAMP] Submitting Agent v12 immediately..."
            kaggle competitions submit -c gemma-4-developer-agent \
                -f /Users/zoro008/PycharmProjects/kaggle2/submission_v12.zip \
                -m "Agent v12 - Contract-First Apex Reactor (Lean 6-Tool Schema, Calibrated 240s/28-Call/8min Budget, Zero ADK Braces, One-Check/One-Repair Rule)"
            sleep 5
            kaggle competitions submissions -c gemma-4-developer-agent | head -n 6
            exit 0
        fi
    else
        echo "[$TIMESTAMP] Warning: Could not find $TARGET_REF in submissions output. Raw output head:"
        echo "$OUTPUT" | head -n 3
    fi

    sleep $POLL_INTERVAL
done
