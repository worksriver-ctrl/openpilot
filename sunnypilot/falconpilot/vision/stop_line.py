import cv2
import numpy as np


def detect(gray):
  if gray.ndim != 2 or gray.dtype != np.uint8 or min(gray.shape) < 64:
    raise ValueError('expected grayscale uint8 image')
  img = cv2.resize(gray, (320, 180), interpolation=cv2.INTER_AREA)
  roi = img[90:]
  mask = cv2.inRange(roi, 200, 255)
  mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 15), np.uint8))
  contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
  candidates = []
  for contour in contours:
    x, y, w, h = cv2.boundingRect(contour)
    if w >= 64 and 3 <= h <= 24 and w >= 5*h and cv2.contourArea(contour) >= 0.5*w*h:
      candidates.append([x, y+90, w, h])
  return dict(status='unconfirmed_horizontal_marking' if candidates else 'no_candidate',
              boxes_320x180=sorted(candidates), stop_line_confirmed=None,
              distance_m=None, allowed=False)
