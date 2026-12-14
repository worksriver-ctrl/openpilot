"""Offline restart gate. Never writes Params or authorizes vehicle control."""
REQUIRED = ('stationary_confirmed', 'api_disabled_confirmed', 'stock_controls_verified', 'logs_available', 'operator_present')


def evaluate(evidence):
  missing = [key for key in REQUIRED if evidence.get(key) is not True]
  return {'checklist_complete': not missing, 'missing': missing, 'control_authorized': False}
