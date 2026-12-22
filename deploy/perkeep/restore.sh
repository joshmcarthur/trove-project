#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname "$0")/../.." && pwd)
COMPOSE_FILE="$ROOT/deploy/perkeep/compose.yaml"
export TROVE_PERKEEP_BUILD_DIR="$ROOT/deploy/perkeep"
PROJECT=${TROVE_PERKEEP_PROJECT:-trove-perkeep}
ARCHIVE=
CONFIRM_CLEAN_RESTORE=false

usage() {
  cat <<'EOF'
Usage: deploy/perkeep/restore.sh --archive FILE --confirm-clean-restore [--project NAME]

Restore a stopped Perkeep full-volume archive into a clean named volume.
This deletes the existing Perkeep volume and containers.
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --project)
      [ "$#" -ge 2 ] || { usage >&2; exit 2; }
      PROJECT=$2
      shift 2
      ;;
    --archive)
      [ "$#" -ge 2 ] || { usage >&2; exit 2; }
      ARCHIVE=$2
      shift 2
      ;;
    --confirm-clean-restore)
      CONFIRM_CLEAN_RESTORE=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      exit 2
      ;;
  esac
done

if [ "$CONFIRM_CLEAN_RESTORE" != true ]; then
  echo "Refusing to restore: pass --confirm-clean-restore" >&2
  usage >&2
  exit 2
fi
if [ -z "$ARCHIVE" ]; then
  usage >&2
  exit 2
fi
ARCHIVE=$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$ARCHIVE")
if [ ! -f "$ARCHIVE" ]; then
  echo "Archive does not exist: $ARCHIVE" >&2
  exit 2
fi

python3 - "$ARCHIVE" <<'PY'
import sys
import tarfile
from pathlib import PurePosixPath

archive = sys.argv[1]
required = {
    "./.config/perkeep/owner-password",
    "./.config/perkeep/identity-secring.gpg",
    "./.config/perkeep/client-config.json",
    "./index.sqlite",
}
with tarfile.open(archive, "r:gz") as tar:
    members = tar.getmembers()
    names = set()
    for member in members:
        path = PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts:
            raise SystemExit(f"unsafe archive member: {member.name}")
        if member.issym() or member.islnk():
            raise SystemExit(f"unsafe archive link: {member.name}")
        if not (member.isreg() or member.isdir()):
            raise SystemExit(f"unsupported archive member: {member.name}")
        names.add(member.name)
missing = sorted(required - names)
if missing:
    raise SystemExit("archive is incomplete; missing " + ", ".join(missing))
PY

compose() {
  docker compose --project-directory "$ROOT" -f "$COMPOSE_FILE" -p "$PROJECT" "$@"
}

compose down --volumes --remove-orphans
compose up --detach --no-start
compose run --rm --no-deps --entrypoint sh perkeep -c \
  'set -eu; umask 077; mkdir -p /var/lib/perkeep; tar -xzf - -C /var/lib/perkeep' \
  <"$ARCHIVE"

printf 'Restored stopped Perkeep archive into the clean volume.\n'
printf 'Start the stack, verify signing and search, then resume other writers.\n'
