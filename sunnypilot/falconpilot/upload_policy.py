"""Falcon Pilot upload policy: no video upload while OnroadUploads is off.

OnroadUploads=0 (app "noVideoUpload" ON) previously only kept the uploader
from running onroad; once parked with a network connection it still queued
qcamera.ts. This policy makes the automatic uploaders skip video files
whenever OnroadUploads is not explicitly on, onroad or parked, while log
files (qlog/rlog) keep uploading as before. Fail-closed: an unreadable or
missing value is treated as off, so video is never uploaded on doubt.
"""
from __future__ import annotations

import os

VIDEO_EXTENSIONS = (".ts", ".hevc", ".mp4", ".mov", ".mkv", ".avi", ".webm")
VIDEO_FILENAMES = {"qcamera.ts", "fcamera.hevc", "ecamera.hevc", "dcamera.hevc"}


def is_video_file(name: str) -> bool:
  base = os.path.basename(str(name)).lower()
  return base in VIDEO_FILENAMES or base.endswith(VIDEO_EXTENSIONS)


def video_upload_allowed(onroad_uploads) -> bool:
  # Only an explicit True allows video; None/False/anything else is off.
  return onroad_uploads is True


def should_skip_upload(name: str, onroad_uploads) -> bool:
  return is_video_file(name) and not video_upload_allowed(onroad_uploads)
