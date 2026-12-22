#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname "$0")/../.." && pwd)
COMPOSE_FILE="$ROOT/deploy/perkeep/compose.yaml"
export TROVE_PERKEEP_BUILD_DIR="$ROOT/deploy/perkeep"
PROJECT=${TROVE_PERKEEP_PROJECT:-trove-perkeep}
OUTPUT=

usage() {
  cat <<'EOF'
Usage: deploy/perkeep/backup.sh [--project NAME] [--output FILE]

Stop the Perkeep stack and write a stopped full-volume archive.
The unencrypted archive contains private credentials and signing keys.
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --project)
      [ "$#" -ge 2 ] || { usage >&2; exit 2; }
      PROJECT=$2
      shift 2
      ;;
    --output)
      [ "$#" -ge 2 ] || { usage >&2; exit 2; }
      OUTPUT=$2
      shift 2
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

if [ -z "$OUTPUT" ]; then
  OUTPUT=$(pwd)/perkeep-$(date -u +%Y%m%dT%H%M%SZ).tar.gz
fi
OUTPUT=$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$OUTPUT")
mkdir -p "$(dirname "$OUTPUT")"
umask 077
TEMP=$(mktemp "$(dirname "$OUTPUT")/.perkeep-backup.XXXXXX")
trap 'rm -f "$TEMP"' EXIT HUP INT TERM

compose() {
  docker compose --project-directory "$ROOT" -f "$COMPOSE_FILE" -p "$PROJECT" "$@"
}

compose down --remove-orphans
compose run --rm --no-deps --entrypoint tar perkeep -czf - -C /var/lib/perkeep . >"$TEMP"

python3 - "$TEMP" <<'PY'
import sys
import tarfile

archive = sys.argv[1]
required = {
    "./.config/perkeep/owner-password",
    "./.config/perkeep/identity-secring.gpg",
    "./.config/perkeep/client-config.json",
    "./index.sqlite",
}
with tarfile.open(archive, "r:gz") as tar:
    members = {member.name for member in tar.getmembers()}
missing = sorted(required - members)
if missing:
    raise SystemExit("backup is incomplete; missing " + ", ".join(missing))
PY

chmod 0600 "$TEMP"
mv -f "$TEMP" "$OUTPUT"
chmod 0600 "$OUTPUT"
trap - EXIT HUP INT TERM
printf 'Wrote stopped Perkeep backup: %s\n' "$OUTPUT"
