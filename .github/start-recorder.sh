#!/usr/bin/env bash
# Starts the option recorder (gmap.yml) when there is still something to record today. Runs in the group "tofc-gmap" wait for each
# other, so a start too many does no harm. Needs GH_TOKEN with actions: write.
set -u
if PYTHONPATH=src python3 -m tofc_internals.handover; then
  gh workflow run gmap.yml --ref main -f loop=true -f force=false -f publish=true && echo "recorder started"
else
  echo "nothing to record any more today"
fi
exit 0
