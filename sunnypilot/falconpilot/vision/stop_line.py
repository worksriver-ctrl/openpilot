import cv2
import numpy as np

def detect(gray):
  if gray.ndim != 2 or gray.dtype != np.uint8 or min(gray.shape) < 64:
    raise ValueError('expected grayscale uint8 image')
  img = cv2.resize(gray, (320, 180), interpolation=cv2.INTER_AREA)
  roi = img[90:]
  mask = cv2.inRange(roi, 200, 255)
  contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
  stripes = []
  for c in contours:
    x,y,w,h = cv2.boundingRect(c)
    if h >= 8 and h >= 1.5*w and w >= 3:
      stripes.append((x,y,w,h))
  crosswalk = len(stripes) >= 3
  mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2,15),np.uint8))
  contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
  candidates = []
  for c in contours:
    x,y,w,h = cv2.boundingRect(c)
    if w >= 64 and 3 <= h <= 24 and w >= 5*h and cv2.contourArea(c) >= 0.5*w*h:
      candidates.append([x,y+90,w,h])
  ambiguous = crosswalk or len(candidates)>1
  status = 'ambiguous_markings' if ambiguous else ('unconfirmed_horizontal_marking' if candidates else 'no_candidate')
  return dict(status=status, boxes_320x180=sorted(candidates),
              crosswalk_candidate=crosswalk, stop_line_confirmed=None,
              distance_m=None, allowed=False)
