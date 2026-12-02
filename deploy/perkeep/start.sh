# Run by compose.yaml as `/bin/sh -eu`. Creates the owner password and
# signing key once in the volume, then starts Perkeep.
config="$HOME/.config/perkeep"
umask 077
mkdir -p "$config"
if [ ! -s "$config/owner-password" ]; then
  od -An -tx1 -N16 /dev/urandom | tr -d ' \n' > "$config/owner-password"
fi
chown 1990:1990 "$config/owner-password" 2>/dev/null || true
chmod 0600 "$config/owner-password"
chown 1990:1990 "$config" "$(dirname "$config")" 2>/dev/null || true
chmod 0700 "$config" "$(dirname "$config")"
# The client config records the key ID. Rebuild it if a start stopped
# between writing the key and writing the config.
if [ ! -s "$config/identity-secring.gpg" ]; then
  rm -f "$config/client-config.json"
  pk-put init --newkey
elif [ ! -s "$config/client-config.json" ]; then
  pk-put init
fi
PERKEEP_PASSWORD=$(cat "$config/owner-password")
PERKEEP_IDENTITY=$(sed -n 's/.*"identity": *"\([^"]*\)".*/\1/p' "$config/client-config.json")
if [ -z "$PERKEEP_IDENTITY" ]; then
  echo "No identity in $config/client-config.json" >&2
  exit 1
fi
export PERKEEP_PASSWORD PERKEEP_IDENTITY
exec perkeepd -configfile=/etc/perkeep/server-config.json -openbrowser=false
