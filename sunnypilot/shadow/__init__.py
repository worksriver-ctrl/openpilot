"""Falcon Pilot Version 1 observation-only shadow perception modules namespace.

All submodules under `sunnypilot.shadow` are strictly observation-only with
ZERO control authority, ZERO driver alerts/sounds, and ZERO Params/EVENTS writes.
"""

OBSERVATION_ONLY = True
CONTROL_AUTHORITY = "ZERO"
MODULES = (
    "stop_sign",
    "traffic_signal",
    "wrong_way",
    "low_speed_close_lead",
    "stopped_lead_alert",
)
