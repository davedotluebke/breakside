#!/bin/bash
# Deploy current working directory to the staging S3 bucket.
# Shares the production exclude list (scripts/deploy-excludes.txt), the list
# of files sent with "Cache-Control: no-cache" (scripts/deploy-revalidate.txt)
# and the deploy-time version stamping scheme (increment-version.py stamp).
# Includes service worker and version.json with no-cache headers.
#
# Usage: ./scripts/deploy-staging.sh ["optional label"]
#
# Prerequisites:
#   - AWS CLI with a "breakside-deploy" profile that can write the bucket and
#     invalidate CloudFront (see AWS_PROFILE below)
#   - S3 bucket: staging.breakside.pro
#
# Optional env vars:
#   STAGING_BUCKET    - S3 bucket name (default: staging.breakside.pro)
#   STAGING_CF_DIST   - CloudFront distribution ID for invalidation (optional)
#   AWS_PROFILE       - AWS profile to deploy as (default: breakside-deploy)

# Ensure full PATH is available (Claude Desktop strips shell PATH)
[[ -f "$HOME/.zshenv" ]] && source "$HOME/.zshenv"

set -euo pipefail

BUCKET="${STAGING_BUCKET:-staging.breakside.pro}"
CF_DIST="${STAGING_CF_DIST:-E12N2STN9MM8FA}"
DIR="$(cd "$(dirname "$0")/.." && pwd)"

# Deploy credentials live in a named AWS profile, not the ambient environment,
# so the shell default can stay an interactive/admin identity. Sourcing
# ~/.zshenv above used to supply the keys; it deliberately no longer does.
# Fail fast with a clear message instead of a confusing S3 error mid-sync.
export AWS_PROFILE="${AWS_PROFILE:-breakside-deploy}"
if ! aws sts get-caller-identity >/dev/null 2>&1; then
  echo "error: AWS profile '$AWS_PROFILE' has no usable credentials." >&2
  echo "       Add it to ~/.aws/credentials, or set AWS_PROFILE to an identity" >&2
  echo "       that can write s3://$BUCKET and invalidate CloudFront $CF_DIST." >&2
  exit 1
fi

LABEL="${1:-}"
STAMP=$(date -u +%Y%m%d%H%M%S)
echo "Deploying $DIR to s3://$BUCKET (stamp: $STAMP${LABEL:+, label: $LABEL}) ..."

# Stamp the deploy-time build number (git rev-list --count HEAD), deployStamp
# and optional deployLabel into temp copies of version.json/service-worker.js.
# The SW cacheName gets a -stg-<stamp> suffix so every staging deploy registers
# as an SW update (purging old CacheStorage on activate) even without a commit.
# The working tree is left untouched. In a shallow clone the stamp refuses
# (the count would be far too low), so this must stay before the first upload.
STAGED_VERSION=$(mktemp)
STAGED_SW=$(mktemp)
(cd "$DIR" && python3 increment-version.py stamp \
    --deploy-stamp "$STAMP" \
    ${LABEL:+--deploy-label "$LABEL"} \
    --cache-suffix "stg-$STAMP" \
    --out-version "$STAGED_VERSION" \
    --out-sw "$STAGED_SW")

# Both shared lists are looked for before anything is uploaded, and a
# missing one stops the deploy here, by name. A loop that cannot open its
# file reads nothing and the script goes on, and there must be no sync
# without the exclude list: it would publish the whole working directory.
for list in deploy-excludes.txt deploy-revalidate.txt; do
  [[ -f "$DIR/scripts/$list" ]] || { echo "ERROR: scripts/$list is missing; nothing was deployed" >&2; exit 1; }
done

# Build --exclude args from the shared exclude list
EXCLUDES=()
while IFS= read -r pattern; do
  [[ -z "$pattern" || "$pattern" == \#* ]] && continue
  EXCLUDES+=(--exclude "$pattern")
done < "$DIR/scripts/deploy-excludes.txt"

# Build --include args from the shared list of files a browser must ask
# about before it uses its copy
REVALIDATE=()
while IFS= read -r pattern; do
  [[ -z "$pattern" || "$pattern" == \#* ]] && continue
  REVALIDATE+=(--include "$pattern")
done < "$DIR/scripts/deploy-revalidate.txt"

aws s3 sync "$DIR" "s3://$BUCKET/" "${EXCLUDES[@]}" --delete

# Send the files of scripts/deploy-revalidate.txt again (every page, script
# and stylesheet), with a header that makes a browser ask the server before
# it uses the copy it holds. Told nothing, a browser keeps a file by its own
# rule of thumb, for hours or days, and shows the old one after a deploy.
# sync cannot do this: it puts one set of headers on whatever it uploads,
# and it skips a file it takes to be unchanged, which would then stay
# without. The filters are read in order and the last match wins:
# everything out, the listed files back in, then the shared exclude list,
# so nothing is sent that the sync above does not deploy. This must come
# after the sync, which replaces a file together with its headers. A
# failure here does not fail the deploy: the files are up already, without
# the header.
if [[ ${#REVALIDATE[@]} -gt 0 ]]; then
  aws s3 cp "$DIR" "s3://$BUCKET/" --recursive \
    --exclude "*" "${REVALIDATE[@]}" "${EXCLUDES[@]}" \
    --cache-control "no-cache" \
    || echo "WARNING: could not set Cache-Control on the pages, scripts and stylesheets; they are deployed without it" >&2
fi

# Upload stamped version.json with no-cache headers
aws s3 cp "$STAGED_VERSION" "s3://$BUCKET/version.json" \
  --cache-control "no-cache, no-store, must-revalidate" \
  --content-type "application/json"

# Upload stamped service worker with no-cache headers
aws s3 cp "$STAGED_SW" "s3://$BUCKET/service-worker.js" \
  --cache-control "no-cache, no-store, must-revalidate" \
  --content-type "application/javascript"

rm -f "$STAGED_VERSION" "$STAGED_SW"

# The standalone viewer that used to sync to /viewer/ is gone (2026-09):
# share links are a route in the PWA now. The PWA sync above runs with
# --delete and nothing excludes viewer/*, so the stale bucket prefix goes
# away on the first deploy after the change.

echo "Deployed to https://staging.breakside.pro"

# Optional CloudFront invalidation
echo "Invalidating CloudFront distribution $CF_DIST ..."
aws cloudfront create-invalidation \
  --distribution-id "$CF_DIST" \
  --paths "/*"
echo "CloudFront invalidation started"
