import unittest
from restart_check import REQUIRED, evaluate

class RestartCheckTest(unittest.TestCase):
  def test_empty(self):
    self.assertEqual(evaluate({})['missing'], list(REQUIRED))
  def test_truthy_not_confirmation(self):
    self.assertFalse(evaluate(dict.fromkeys(REQUIRED, 1))['checklist_complete'])
  def test_complete_never_authorizes(self):
    result = evaluate(dict.fromkeys(REQUIRED, True))
    self.assertTrue(result['checklist_complete'])
    self.assertFalse(result['control_authorized'])

if __name__ == '__main__':
  unittest.main()
