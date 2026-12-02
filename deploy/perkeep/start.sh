# Run by compose.yaml as `/bin/sh -eu`. Creates the owner password and
# signing key once in the volume, then starts Perkeep.
config="$HOME/.config/perkeep"
umask 077
mkdir -p "$config"
if [ ! -s "$config/owner-password" ]; then
  od -An -tx1 -N16 /dev/urandom | tr -d ' \n' > "$config/owner-password"
fi
if [ ! -s "$config/identity-secring.gpg" ]; then
  pk-put init --newkey
fi
PERKEEP_PASSWORD=$(cat "$config/owner-password")
PERKEEP_IDENTITY=$(sed -n 's/.*"identity": *"\([^"]*\)".*/\1/p' "$config/client-config.json")
if [ -z "$PERKEEP_IDENTITY" ]; then
  echo "No identity in $config/client-config.json" >&2
  exit 1
fi
export PERKEEP_PASSWORD PERKEEP_IDENTITY
exec perkeepd -configfile=/etc/perkeep/server-config.json -openbrowser=false
