#!/bin/bash

set -euo pipefail

APPLE_RELEASE_HOME="${APPLE_RELEASE_HOME:-$HOME/apple-release}"
# shellcheck disable=SC1091
source "${APPLE_RELEASE_HOME}/lib/common.sh"
apple_release_load_project_env "${APPLE_RELEASE_PROJECT:-}"

PROFILE_NAME="${NOTARY_PROFILE:?Set NOTARY_PROFILE}"
SIGNING_KEYCHAIN="${SIGNING_KEYCHAIN:-$HOME/Library/Keychains/login.keychain-db}"
apple_release_unlock_keychain

if [[ -n "${ASC_KEY_FILEPATH:-}" && -n "${ASC_KEY_ID:-}" && -n "${ASC_ISSUER_ID:-}" ]]; then
  apple_release_notarytool store-credentials "$PROFILE_NAME" \
    --key "$ASC_KEY_FILEPATH" \
    --key-id "$ASC_KEY_ID" \
    --issuer "$ASC_ISSUER_ID" \
    --keychain "$SIGNING_KEYCHAIN" \
    --validate
else
  APPLE_ID="${APPLE_ID:?Set APPLE_ID or ASC_KEY_FILEPATH/ASC_KEY_ID/ASC_ISSUER_ID}"
  TEAM_ID="${TEAM_ID:?Set TEAM_ID when using Apple ID credentials}"
  APPLE_APP_PASSWORD="${APPLE_APP_PASSWORD:-${APP_SPECIFIC_PASSWORD:-}}"

  if [[ -n "$APPLE_APP_PASSWORD" ]]; then
    if [[ "$APPLE_APP_PASSWORD" == *$'\n'* || "$APPLE_APP_PASSWORD" == *$'\r'* ]]; then
      echo "APPLE_APP_PASSWORD must not contain newline characters." >&2
      exit 1
    fi

    if ! command -v python3 >/dev/null 2>&1; then
      echo "Non-interactive Apple ID notary setup requires python3 PTY support, or configure App Store Connect API keys (ASC_KEY_FILEPATH, ASC_KEY_ID, ASC_ISSUER_ID)." >&2
      exit 1
    fi

    printf '%s' "$APPLE_APP_PASSWORD" | python3 -c '
import errno
import fcntl
import os
import pty
import select
import subprocess
import sys
import termios
import time

password = sys.stdin.read()
child_env = dict(os.environ)
for key in ("APPLE_APP_PASSWORD", "APP_SPECIFIC_PASSWORD"):
    child_env.pop(key, None)

master_fd, slave_fd = pty.openpty()
attrs = termios.tcgetattr(slave_fd)
attrs[3] &= ~termios.ECHO
termios.tcsetattr(slave_fd, termios.TCSANOW, attrs)

def setup_ctty():
    os.setsid()
    fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)

proc = subprocess.Popen(
    sys.argv[1:],
    stdin=slave_fd,
    stdout=slave_fd,
    stderr=slave_fd,
    env=child_env,
    preexec_fn=setup_ctty,
    close_fds=True,
)
os.close(slave_fd)

sent = False
buf = b""
start = time.monotonic()
try:
    while True:
        timeout = 0.1 if not sent else 0.2
        rlist, _, _ = select.select([master_fd], [], [], timeout)
        if rlist:
            try:
                chunk = os.read(master_fd, 4096)
            except OSError as exc:
                if exc.errno == errno.EIO:
                    break
                raise
            if not chunk:
                break
            os.write(sys.stdout.fileno(), chunk)
            buf += chunk.lower()
            if not sent and (b"password" in buf or b":" in buf):
                os.write(master_fd, (password + "\n").encode("utf-8"))
                sent = True
        else:
            if proc.poll() is not None:
                break
            if not sent and (time.monotonic() - start) >= 0.2:
                os.write(master_fd, (password + "\n").encode("utf-8"))
                sent = True
finally:
    os.close(master_fd)

sys.exit(proc.wait())
' xcrun notarytool store-credentials "$PROFILE_NAME" \
      --apple-id "$APPLE_ID" \
      --team-id "$TEAM_ID" \
      --keychain "$SIGNING_KEYCHAIN" \
      --validate
  elif [[ -t 0 ]]; then
    apple_release_notarytool store-credentials "$PROFILE_NAME" \
      --apple-id "$APPLE_ID" \
      --team-id "$TEAM_ID" \
      --keychain "$SIGNING_KEYCHAIN" \
      --validate
  else
    echo "Apple ID notary setup requires an interactive TTY or APPLE_APP_PASSWORD (via PTY); for non-interactive runs, configure App Store Connect API keys (ASC_KEY_FILEPATH, ASC_KEY_ID, ASC_ISSUER_ID)." >&2
    exit 1
  fi
fi

echo "Stored notary profile: $PROFILE_NAME"
