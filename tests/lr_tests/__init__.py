"""Lobster Roll's tests. Kept apart from DumbConvert's, and never named after an app package.

Like DumbConvert's tests, they never touch your own settings: `support` points DumbConvert at a
temporary store, and Lobster Roll's settings are pointed at the same one here.

DumbConvert's `support` never removes its scratch folder (`support.TMP`, about 2.2 GB after a full
run), so repeated runs fill the disk. It is removed here when the test process exits.
"""

import atexit
import shutil

import support

import lobster_roll.prefs

lobster_roll.prefs.settings = support._isolated_settings

atexit.register(shutil.rmtree, support.TMP, ignore_errors=True)
