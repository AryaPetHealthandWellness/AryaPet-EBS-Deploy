#!/bin/sh
# Runs once per container start, before the API/worker come up. Safe on every deploy
# (including redeploys with no new migrations) since `alembic upgrade head` is a no-op
# once the DB is already at head. Container fails to start if the migration fails,
# rather than serving traffic against a schema the code doesn't match.
set -e

alembic upgrade head

# Refreshes published_reference_ranges (dog/cat normal ranges) from the CSV that shipped
# with this code. Never fatal: without it, results are judged only against the ranges
# reports print. See app/services/published_ranges.py.
python -m app.services.published_ranges \
    || echo "WARNING: published reference ranges failed to load; starting without them"

# Fills the venom_* tables from the VeNom workbook in S3, once per release. Never fatal:
# the API doesn't need these tables to serve, so a missing file or a failed load only
# leaves a warning in the logs. See app/services/venom_loader.py.
if [ -n "$VENOM_WORKBOOK_URI" ]; then
    python -m app.services.venom_loader --skip-if-loaded "$VENOM_WORKBOOK_URI" \
        || echo "WARNING: VeNom load from $VENOM_WORKBOOK_URI failed; starting without it"
fi

exec supervisord -c supervisord.conf
