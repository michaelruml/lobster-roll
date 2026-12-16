"""Lobster Roll's tests. Kept apart from DumbConvert's, and never named after an app package.

Like DumbConvert's tests, they never touch your own settings: `support` points DumbConvert at a
temporary store, and Lobster Roll's settings are pointed at the same one here.
"""

import support

import lobster_roll.prefs

lobster_roll.prefs.settings = support._isolated_settings
