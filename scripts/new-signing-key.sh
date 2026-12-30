#!/usr/bin/env bash
# Create the key that signs the store. Run it once, on your own computer, after
# scripts/setup-github.sh.
#
#   scripts/new-signing-key.sh OWNER/REPOSITORY BACKUP_FILE
#
# The private key goes to the GitHub environment "signing" and to BACKUP_FILE,
# encrypted with a passphrase of your choice. Keep that file off this
# computer: without it, a lost key means a new one, and everyone who uses the
# store has to accept its new fingerprint by hand.
set -euo pipefail
umask 077
usage="usage: scripts/new-signing-key.sh OWNER/REPOSITORY BACKUP_FILE"
repo="${1:?$usage}"
backup="${2:?$usage}"
keyring="$(cd "$(dirname "$0")/.." && pwd)/keyring"

if [[ -e "$keyring/trusted.gpg" ]]; then
  echo "error: this store already has a key ($keyring/trusted.gpg)" >&2
  exit 1
fi
if [[ -e "$backup" ]]; then
  echo "error: $backup already exists" >&2
  exit 1
fi

while true; do
  read -rsp "Passphrase for the backup of the key (12 characters or more): " passphrase || exit 1
  echo
  if ((${#passphrase} < 12)); then
    echo "Too short: at least 12 characters are needed. Nothing was created, try again."
    continue
  fi
  read -rsp "Same passphrase again: " again || exit 1
  echo
  [[ "$passphrase" != "$again" ]] || break
  echo "The two passphrases differ. Nothing was created, try again."
done

GNUPGHOME="$(mktemp -d)"
export GNUPGHOME
trap 'gpgconf --kill all; rm -rf "$GNUPGHOME"' EXIT

gpg --batch --quiet --passphrase '' --quick-gen-key "paperwoob module store" ed25519 sign never
gpg --batch --quiet --armor --export-secret-keys |
  gpg --batch --quiet --pinentry-mode loopback --passphrase-fd 3 --symmetric --output "$backup" \
    3< <(printf '%s' "$passphrase")
gpg --batch --quiet --armor --export-secret-keys |
  gh secret set STORE_SIGNING_KEY --env signing --repo "$repo"

# Last: a failure above leaves the store without a key, and the script can run again.
umask 022
mkdir -p "$keyring"
date -u +%Y%m%d%H%M >"$keyring/key_update"
gpg --batch --quiet --export >"$keyring/trusted.gpg"
echo "SHA-256 of the keyring, to compare when adding the store to paperwoob:"
python3 -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' \
  "$keyring/trusted.gpg"
echo "Backup: $backup. Commit keyring/, never the backup."
