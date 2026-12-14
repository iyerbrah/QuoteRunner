#!/bin/bash
# One-time setup that lets GitHub Actions deploy QuoteRunner. Run on the server as root, from a
# checkout of the repo:
#
#   sudo bash deploy/server/setup-github-deploy.sh quoterunner_deploy.pub
#
# where quoterunner_deploy.pub is the public half of the key GitHub will use. It:
#   1. installs quoterunner-deploy (from the same folder as this script) to /usr/local/sbin, owned by root;
#   2. creates a "qrdeploy" user with no password, whose only SSH key can run nothing but quoterunner-deploy;
#   3. lets "qrdeploy" run exactly that one script as root without a password.
#
# Its own user, not Jhola's "deploy": Jhola's setup rewrites that user's key file, which would
# silently remove this key. Safe to run again, e.g. to install a newer quoterunner-deploy or
# replace the key.

set -euo pipefail

if [[ $(id -u) -ne 0 ]]; then
  echo "Run this with sudo: sudo bash $0 <public key file>" >&2
  exit 1
fi
PUBKEY_FILE=${1:-}
if [[ -z $PUBKEY_FILE || ! -f $PUBKEY_FILE ]]; then
  echo "Usage: sudo bash $0 <public key file, e.g. quoterunner_deploy.pub>" >&2
  exit 1
fi
PUBKEY=$(head -n 1 "$PUBKEY_FILE")
if [[ ! $PUBKEY =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+(\ .*)?$ ]]; then
  echo "$PUBKEY_FILE doesn't look like an ed25519 public key (it should start with ssh-ed25519)." >&2
  exit 1
fi
HERE=$(cd "$(dirname "$0")" && pwd)
USER_NAME=qrdeploy

echo "→ Checking the app"
for need in /opt/quoterunner/.git /opt/quoterunner/venv/bin/pip; do
  [[ -e $need ]] || { echo "$need is missing: do the first-time setup in deploy/README.md first." >&2; exit 1; }
done
command -v git > /dev/null || apt-get install -y git

echo "→ Installing /usr/local/sbin/quoterunner-deploy"
install -o root -g root -m 755 "$HERE/quoterunner-deploy" /usr/local/sbin/quoterunner-deploy

echo "→ Creating the $USER_NAME user"
if ! id "$USER_NAME" > /dev/null 2>&1; then
  # /bin/sh (not nologin) because sshd runs the forced command below through the user's shell.
  useradd --system --create-home --shell /bin/sh "$USER_NAME"
fi
passwd -l "$USER_NAME" > /dev/null # no password login, ever

# The key can only run quoterunner-deploy, with the commit SHA GitHub sends as its one argument
# ($SSH_ORIGINAL_COMMAND is passed as a single quoted word and checked by the script).
# "restrict" turns off terminals, port forwarding and agent forwarding.
# root owns the file, so the user can't change its own key.
HOME_DIR=$(getent passwd "$USER_NAME" | cut -d: -f6)
install -d -o root -g root -m 755 "$HOME_DIR/.ssh"
printf 'restrict,command="sudo -n /usr/local/sbin/quoterunner-deploy \\"$SSH_ORIGINAL_COMMAND\\"" %s\n' "$PUBKEY" > "$HOME_DIR/.ssh/authorized_keys"
chown root:root "$HOME_DIR/.ssh/authorized_keys"
chmod 644 "$HOME_DIR/.ssh/authorized_keys"

echo "→ Allowing $USER_NAME to run quoterunner-deploy (and nothing else) as root"
RULE=/etc/sudoers.d/quoterunner-deploy
printf '%s ALL=(root) NOPASSWD: /usr/local/sbin/quoterunner-deploy\n' "$USER_NAME" > "$RULE"
chmod 440 "$RULE"
# A broken sudoers file can lock everyone out of sudo, so check it and remove it if anything's off.
if command -v visudo > /dev/null && ! visudo -cf "$RULE" > /dev/null; then
  rm -f "$RULE"
  echo "The sudo rule didn't pass visudo's check, so it was removed. Nothing else changed in sudo." >&2
  exit 1
fi
if ! sudo -l -U "$USER_NAME" 2> /dev/null | grep -q /usr/local/sbin/quoterunner-deploy; then
  rm -f "$RULE"
  echo "sudo didn't accept the rule, so it was removed. Nothing else changed in sudo." >&2
  exit 1
fi

# sshd may only allow listed users; say so rather than editing sshd_config.
if sshd -T 2> /dev/null | grep -qi '^allowusers '; then
  if ! sshd -T 2> /dev/null | grep -i '^allowusers ' | grep -qw "$USER_NAME"; then
    echo "Note: sshd's AllowUsers doesn't list $USER_NAME, so GitHub can't log in yet. Add it to AllowUsers and reload ssh." >&2
  fi
fi

echo "✓ GitHub deploy access for QuoteRunner is set up."
