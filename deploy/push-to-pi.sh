#!/usr/bin/env bash
# Copy this checkout to a Raspberry Pi over SSH and run the setup there.
#   ./deploy/push-to-pi.sh pi@raspberrypi.local
# Works even though the GitHub repo is private: nothing is downloaded on the Pi.
set -euo pipefail
TARGET=${1:?usage: ./deploy/push-to-pi.sh user@pi-hostname}
cd "$(dirname "$0")/.."
echo "==> Copying hauslib to $TARGET:~/hauslib"
# tar over ssh: works on a fresh Pi that doesn't have rsync yet
COPYFILE_DISABLE=1 tar -czf - --exclude .venv --exclude .env --exclude __pycache__ --exclude .git --exclude .DS_Store . \
  | ssh "$TARGET" "rm -rf ~/hauslib && mkdir -p ~/hauslib && tar -xzf - -C ~/hauslib"
echo "==> Running setup on the Pi"
ssh -t "$TARGET" "cd ~/hauslib && ./deploy/pi-setup.sh"
