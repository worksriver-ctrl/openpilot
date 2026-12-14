#!/usr/bin/env python3
"""Lightweight supervisor wrapper to run /data/tailscale/tailscaled via openpilot manager."""
import os
import signal
import subprocess
import sys

TAILSCALED = "/data/tailscale/tailscaled"
STATE_PATH = "/data/tailscale/tailscaled.state"
SOCK_PATH = "/data/tailscale/tailscaled.sock"


def main() -> None:
  if not os.path.exists(TAILSCALED):
    return

  cmd = [
    "sudo",
    "-n",
    TAILSCALED,
    f"--state={STATE_PATH}",
    f"--socket={SOCK_PATH}",
    "--port=41641",
  ]
  proc = subprocess.Popen(cmd)

  def _stop(signum, frame):
    try:
      proc.terminate()
    except Exception:
      pass

  signal.signal(signal.SIGTERM, _stop)
  signal.signal(signal.SIGINT, _stop)

  try:
    proc.wait()
  finally:
    if proc.poll() is None:
      proc.kill()


if __name__ == "__main__":
  main()
