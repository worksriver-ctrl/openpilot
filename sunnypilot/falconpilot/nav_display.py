"""Falcon: show the phone's navigation guidance (read from Yahoo!カーナビ) on the Comma 4 road view.

Display only. The phone sends "distance + direction" to falconpilot_api, which writes NAV_PATH. This card draws
an arrow and the distance in the top-right corner of the road view. It hides itself when
  - an alert is on screen (alerts come first),
  - the guidance is older than STALE_S (phone gone, app closed, signal lost),
  - anything at all goes wrong (it then stays off until the UI restarts; the road view keeps running).
The kanji of the direction words are not in the Comma 4 font, so the direction is drawn as an arrow.
"""
from __future__ import annotations

import json
import math
import os
import time

import pyray as rl

NAV_PATH = os.getenv("FALCONPILOT_NAV_PATH", "/dev/shm/falcon_nav.json")
STALE_S = 3.0
READ_EVERY_S = 0.25
MAX_FUTURE_S = 5.0

CARD_W = 200
CARD_H = 72
CARD_MARGIN = 10
ICON = 56
FONT_SIZE = 46

ARROW_CODES = {"straight", "right", "left", "slight_right", "slight_left", "keep_right", "keep_left", "uturn",
               "destination", "waypoint", "exit", "entrance", "merge", "fork", "toll", "unknown"}


def format_distance(d: int) -> str:
  if d < 1000:
    return f"{int(d)}m"
  km = d / 1000.0
  return f"{km:.1f}km" if km < 10 else f"{int(round(km))}km"


def read_nav(path: str = NAV_PATH) -> dict | None:
  """Latest guidance from the phone, or None. Never raises."""
  try:
    with open(path, encoding="utf-8") as fh:
      nav = json.load(fh)
  except (OSError, ValueError):
    return None
  if not isinstance(nav, dict) or isinstance(nav.get("t"), bool) or not isinstance(nav.get("t"), (int, float)) or nav["t"] != nav["t"] or abs(nav["t"]) == float("inf"):
    return None
  return nav


def visible_nav(nav: dict | None, now: float, alert_free: bool) -> dict | None:
  """What to show right now, or None. Pure, so it can be tested without a screen."""
  if not alert_free or not isinstance(nav, dict) or nav.get("active") is not True:
    return None
  age = now - float(nav["t"])
  if age > STALE_S or age < -MAX_FUTURE_S:
    return None
  d = nav.get("distance_m")
  if isinstance(d, bool) or not isinstance(d, (int, float)) or d != d or abs(d) == float("inf") or d < 0:
    return None
  code = nav.get("code") if nav.get("code") in ARROW_CODES else "unknown"
  return {"distance": format_distance(int(d)), "code": code}


# --- arrow shapes in a unit box (0..1, y down), last segment gets the arrow head ---
_PATHS = {
  "straight": [(0.5, 0.95), (0.5, 0.1)],
  "unknown": [(0.5, 0.95), (0.5, 0.1)],
  "merge": [(0.5, 0.95), (0.5, 0.1)],
  "entrance": [(0.5, 0.95), (0.5, 0.1)],
  "toll": [(0.5, 0.95), (0.5, 0.1)],
  "waypoint": [(0.5, 0.95), (0.5, 0.1)],
  "right": [(0.35, 0.95), (0.35, 0.45), (0.92, 0.45)],
  "left": [(0.65, 0.95), (0.65, 0.45), (0.08, 0.45)],
  "slight_right": [(0.35, 0.95), (0.35, 0.6), (0.85, 0.12)],
  "slight_left": [(0.65, 0.95), (0.65, 0.6), (0.15, 0.12)],
  "keep_right": [(0.4, 0.95), (0.4, 0.6), (0.75, 0.3), (0.75, 0.08)],
  "keep_left": [(0.6, 0.95), (0.6, 0.6), (0.25, 0.3), (0.25, 0.08)],
  "exit": [(0.6, 0.95), (0.6, 0.6), (0.2, 0.15)],
  "fork": [(0.5, 0.95), (0.5, 0.55), (0.85, 0.12)],
  # Japan drives on the left: a U-turn goes up, over to the right, and back down
  "uturn": [(0.3, 0.95), (0.3, 0.25), (0.7, 0.25), (0.7, 0.62)],
}


def _tri(a, b, c, color) -> None:
  # raylib only fills counter-clockwise triangles; drawing both windings is cheap and always shows one
  rl.draw_triangle(a, b, c, color)
  rl.draw_triangle(a, c, b, color)


def draw_arrow(code: str, x: float, y: float, size: float, color) -> None:
  if code == "destination":
    cx, cy = x + size / 2, y + size / 2
    rl.draw_circle_lines(int(cx), int(cy), size * 0.4, color)
    rl.draw_circle(int(cx), int(cy), size * 0.18, color)
    return
  pts = [rl.Vector2(x + px * size, y + py * size) for px, py in _PATHS.get(code, _PATHS["unknown"])]
  thick = max(5.0, size * 0.15)
  head = size * 0.36
  # stop the last line a little before the tip so the head stays sharp
  a, b = pts[-2], pts[-1]
  dx, dy = b.x - a.x, b.y - a.y
  length = math.hypot(dx, dy) or 1.0
  ux, uy = dx / length, dy / length
  base = rl.Vector2(b.x - ux * head * 0.8, b.y - uy * head * 0.8)
  for p, q in zip(pts[:-2], pts[1:-1]):
    rl.draw_line_ex(p, q, thick, color)
    rl.draw_circle(int(q.x), int(q.y), thick / 2, color)
  rl.draw_line_ex(a, base, thick, color)
  # arrow head
  nx, ny = -uy, ux
  left = rl.Vector2(b.x - ux * head + nx * head * 0.55, b.y - uy * head + ny * head * 0.55)
  right = rl.Vector2(b.x - ux * head - nx * head * 0.55, b.y - uy * head - ny * head * 0.55)
  _tri(b, left, right, color)


class NavCard:
  """Top-right guidance card. render(rect, alert_free) is called every frame by the road view."""

  def __init__(self, path: str = NAV_PATH):
    self._path = path
    self._nav: dict | None = None
    self._last_read = 0.0
    self._disabled = False
    self._font = None

  def _font_bold(self):
    if self._font is None:
      from openpilot.system.ui.lib.application import gui_app, FontWeight
      self._font = gui_app.font(FontWeight.BOLD)
    return self._font

  def render(self, rect, alert_free: bool) -> None:
    if self._disabled:
      return
    try:
      now = time.time()
      if now - self._last_read >= READ_EVERY_S:
        self._last_read = now
        self._nav = read_nav(self._path)
      shown = visible_nav(self._nav, now, alert_free)
      if shown is None:
        return
      self._draw(rect, shown)
    except Exception:
      # Never let the guidance card break the driving view.
      self._disabled = True

  def _draw(self, rect, shown: dict) -> None:
    from openpilot.system.ui.lib.text_measure import measure_text_cached
    x = rect.x + rect.width - CARD_W - CARD_MARGIN
    y = rect.y + CARD_MARGIN
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, CARD_W, CARD_H), 0.3, 8, rl.Color(0, 0, 0, 170))
    draw_arrow(shown["code"], x + 10, y + (CARD_H - ICON) / 2, ICON, rl.Color(56, 189, 248, 255))
    font = self._font_bold()
    text = shown["distance"]
    size = measure_text_cached(font, text, FONT_SIZE)
    tx = x + 10 + ICON + 8
    room = CARD_W - (tx - x) - 8
    font_size = FONT_SIZE if size.x <= room else max(24, int(FONT_SIZE * room / max(size.x, 1)))
    size = measure_text_cached(font, text, font_size)
    rl.draw_text_ex(font, text, rl.Vector2(tx, y + (CARD_H - size.y) / 2), font_size, 0, rl.WHITE)
