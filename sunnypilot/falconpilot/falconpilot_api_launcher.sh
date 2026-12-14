#!/usr/bin/env bash
# Falcon Pilot API launcher.
# Started by the manager as a NativeProcess so the API module is NOT
# pre-imported by the manager: an API import failure can no longer
# stop the whole boot. exec replaces bash so SIGINT reaches Python.
set -e
cd "$(dirname "$0")/../.."
exec python3 -m sunnypilot.falconpilot.falconpilot_api
