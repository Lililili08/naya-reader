# Read-only: is the IFTTT key saved? Calls nothing, prints no secret.
[ -n "$IFTTT_KEY" ] && echo "::notice::IFTTT_KEY present, length ${#IFTTT_KEY}" || echo "::notice::IFTTT_KEY missing"
