#!/usr/bin/env python3
from itertools import chain
import os
from openpilot.common.basedir import BASEDIR
from openpilot.system.ui.lib.multilang import SYSTEM_UI_DIR, UI_DIR, TRANSLATIONS_DIR, multilang
from openpilot.selfdrive.ui.translations.potools import extract_strings, generate_pot, merge_po, init_po

LANGUAGES_FILE = os.path.join(str(TRANSLATIONS_DIR), "languages.json")
POT_FILE = os.path.join(str(TRANSLATIONS_DIR), "app.pot")


def update_translations():
  # Falcon Pilot: stock walked only widgets/layouts/onroad (211 strings),
  # leaving most UI strings untranslatable. Walk the whole selfdrive/ui
  # tree (557 strings at HEAD 802cfde) so Japanese coverage is complete.
  files = []
  for root, _, filenames in chain(os.walk(SYSTEM_UI_DIR), os.walk(UI_DIR)):
    if os.path.basename(root) == "translations":
      continue
    for filename in filenames:
      if filename.endswith(".py"):
        files.append(os.path.relpath(os.path.join(root, filename), BASEDIR))

  entries = extract_strings(sorted(set(files)), BASEDIR)
  generate_pot(entries, POT_FILE)

  for name in multilang.languages.values():
    po_file = os.path.join(TRANSLATIONS_DIR, f"app_{name}.po")
    if os.path.exists(po_file):
      merge_po(po_file, POT_FILE)
    else:
      init_po(POT_FILE, po_file, name)


if __name__ == "__main__":
  update_translations()
