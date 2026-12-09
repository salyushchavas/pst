#!/bin/sh
# Container start. Cloud volumes (Railway, many Kubernetes setups) are mounted owned by root, so the container
# starts as root only to give the work folder to the "pstv" user, then runs the viewer as that user with no
# extra rights. Started as a non-root user already (docker run --user ...), it just runs the viewer.
set -eu

# On Railway, keep files on the attached volume wherever it is mounted.
if [ -n "${RAILWAY_VOLUME_MOUNT_PATH:-}" ] && [ "${PSTV_WORK_DIR:-/data/work}" = "/data/work" ]; then
  PSTV_WORK_DIR="${RAILWAY_VOLUME_MOUNT_PATH%/}/work"
  export PSTV_WORK_DIR
fi
WORK="${PSTV_WORK_DIR:-/data/work}"

if [ "$(id -u)" = "0" ]; then
  if ! { mkdir -p "$WORK" && chown pstv:pstv "$WORK" && chmod 700 "$WORK"; }; then
    echo "Note: could not prepare $WORK for the pstv user; the viewer will explain what is wrong." >&2
  fi
  DROP="setpriv --reuid=10001 --regid=10001 --clear-groups --no-new-privs"
  # Also clear inherited and bounding capabilities where the platform allows it.
  if $DROP --inh-caps=-all --bounding-set=-all true 2>/dev/null; then
    DROP="$DROP --inh-caps=-all --bounding-set=-all"
  fi
  exec $DROP env HOME=/tmp "$@"
fi
exec "$@"
