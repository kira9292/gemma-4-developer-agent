#!/usr/bin/env bash
set -u

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Starting Auto-Submit Monitor for Agent v13..."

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
            
            # Attempt to submit Agent v13 with retry
            SUBMITTED=0
            for i in 1 2 3 4 5; do
                echo "[$TIMESTAMP] Submitting Agent v13 (Attempt $i/5)..."
                if kaggle competitions submit -c gemma-4-developer-agent \
                    -f /Users/zoro008/PycharmProjects/kaggle2/submission_v13.zip \
                    -m "Agent v13 - Apex Specialist Reactor (Hub-Guided Localization, 16k Token Headroom, 240s/28-Call Budget, Zero-Brace Contract)"; then
                    echo "[$TIMESTAMP] Successfully submitted Agent v13!"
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
            echo "[$TIMESTAMP] === Agent v11 ($TARGET_REF) finished with ERROR! ==="
            echo "[$TIMESTAMP] Submitting Agent v13 immediately..."
            kaggle competitions submit -c gemma-4-developer-agent \
                -f /Users/zoro008/PycharmProjects/kaggle2/submission_v13.zip \
                -m "Agent v13 - Apex Specialist Reactor (Hub-Guided Localization, 16k Token Headroom, 240s/28-Call Budget, Zero-Brace Contract)"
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
