#!/usr/bin/env bash
# Grants (or removes) the `staff` custom claim on an Identity Platform user, so their ID token can
# read the handoff queue (GET /v1/handoffs, ADR 0008). Never self-service: only the project owner,
# from their own machine. The claim reaches the user's token at its next refresh (within an hour)
# or their next sign-in.
#
# Run from the repo root:
#   bash infra/scripts/set-staff.sh <uid>            # grant
#   bash infra/scripts/set-staff.sh <uid> --remove   # remove
# The uid is the user's Identity Platform user ID (the token's sub), never committed.
# Needs: .env with GCP_PROJECT_ID; gcloud logged in as the project owner; curl.
set -euo pipefail

set -a
# shellcheck disable=SC1091
source .env
set +a
: "${GCP_PROJECT_ID:?set GCP_PROJECT_ID in .env}"

uid="${1:?usage: set-staff.sh <uid> [--remove]}"
case "$uid" in
  *[!A-Za-z0-9]*) echo "A uid has letters and digits only." >&2; exit 2 ;;
esac
if [ "${2:-}" = "--remove" ]; then claims='{}'; else claims='{"staff": true}'; fi

# customAttributes is a JSON string inside the JSON body, and replaces all of the user's claims.
body="$(CLAIMS="$claims" UID_="$uid" python3 -c \
  'import json, os; print(json.dumps({"localId": os.environ["UID_"], "customAttributes": os.environ["CLAIMS"]}))')"
curl -fsS -o /dev/null -X POST \
  "https://identitytoolkit.googleapis.com/v1/projects/${GCP_PROJECT_ID}/accounts:update" \
  -H "Authorization: Bearer $(gcloud auth print-access-token)" \
  -H "x-goog-user-project: ${GCP_PROJECT_ID}" \
  -H "Content-Type: application/json" \
  --data "$body"
echo "Set the claims of ${uid:0:4}… to ${claims}."
