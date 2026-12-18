"""The user and contributor docs: their links lead somewhere, and what they promise matches the code.

README.md (Lobster Roll section), CONTRIBUTING.md, docs/USER_GUIDE.md, docs/RELEASING.md and docs/ROADMAP.md. Every
relative link must name a file that exists and, with a `#fragment`, a heading in it (GitHub's anchors).
The film numbers the User Guide spells out come from their constants, and the commands, labels and
RESULT lines the docs quote must still be the code's.
"""

import re
import unittest
from pathlib import Path

from lobster_roll.advance import strategy, strip
from lobster_roll.capture import page, roll_job

REPO = Path(__file__).resolve().parents[2]
DOCS = ("README.md", "CONTRIBUTING.md", "docs/USER_GUIDE.md", "docs/RELEASING.md", "docs/ROADMAP.md")
LINK = re.compile(r"\]\(([^)\s]+)\)")
FENCE = re.compile(r"^```.*?^```", re.S | re.M)


def text(name: str) -> str:
    return (REPO / name).read_text(encoding="utf-8")


def flat(s: str) -> str:
    """`s` with every run of white space (a line break in the Markdown, a blockquote's `>`) as one space."""
    return " ".join(s.replace("\n> ", "\n").split())


def anchor(heading: str) -> str:
    """GitHub's anchor for a heading: lower case, punctuation dropped, spaces to hyphens."""
    heading = re.sub(r"[`*]", "", heading.strip().lower())
    heading = re.sub(r"[^\w\- ]", "", heading)
    return heading.replace(" ", "-")


def anchors(path: Path) -> set[str]:
    body = FENCE.sub("", path.read_text(encoding="utf-8"))
    return {anchor(m.group(1)) for m in re.finditer(r"^#{1,6}\s+(.+)$", body, re.M)}


class LinksTest(unittest.TestCase):
    def test_relative_links_resolve(self):
        for name in DOCS:
            base = (REPO / name).parent
            for target in LINK.findall(FENCE.sub("", text(name))):
                if re.match(r"[a-z]+:", target):
                    continue                                        # https://, mailto:
                with self.subTest(doc=name, link=target):
                    path_part, _, fragment = target.partition("#")
                    path = (base / path_part).resolve() if path_part else REPO / name
                    self.assertTrue(path.exists(), f"{name} links to {target}, which does not exist")
                    if fragment and path.suffix == ".md":
                        self.assertIn(fragment, anchors(path), f"{name}: no heading #{fragment} in {path.name}")

    def test_anchor(self):
        self.assertEqual(anchor('macOS: when the camera is "in use"'), "macos-when-the-camera-is-in-use")
        self.assertEqual(anchor("4. Versioning"), "4-versioning")


class UserGuideTest(unittest.TestCase):
    guide = flat(text("docs/USER_GUIDE.md"))

    def test_film_numbers_match_the_constants(self):
        self.assertIn(f"{strip.MIN_STRIP_MM:g} mm", self.guide)
        self.assertIn(f"{strip.RECOMMENDED_STRIP_MM:g} mm", self.guide)
        self.assertIn(f"{strip.NIP_SPACING_MM:g} mm apart", self.guide)
        self.assertIn(f"{strategy.DEFAULT_LEADER_MM:g} mm leader", self.guide)
        self.assertIn(f"standard ({strategy.PRESETS['35 mm'].pitch_mm:g} mm)", self.guide)

    def test_quotes_the_apps_own_words(self):
        for words in (strategy.FILM_PARTS_CHECK, roll_job.NOT_RAW.split(".")[0], roll_job.TOO_SHORT,
                      "Load the first strip, leader first, then click Continue.",
                      page.LINK_BADGES["simulator"][0], "Simulator › Show Simulator…",
                      "Something went wrong. Use Copy Diagnostics in Settings › About and send the file to us."):
            with self.subTest(words=words):
                self.assertIn(flat(words), self.guide)

    def test_covers_install_simulator_and_usb(self):
        for words in ("Open Anyway", "Control-click", "once for each copy", "--simulate", "--robolobster-sim",
                      "--device socket://", "SIMULATOR.md", "at least 900 mA; avoid unpowered hubs",
                      "inner grooves", "outer grooves", "Kapton", "has not been tried on the hardware"):
            with self.subTest(words=words):
                self.assertIn(flat(words), self.guide)


class ReleasingTest(unittest.TestCase):
    def test_result_lines_are_the_scripts(self):
        script = text("packaging/sign_and_notarize.sh")
        releasing = flat(text("docs/RELEASING.md"))
        for result in ("developer-id-signed, notarised", "ad-hoc signed (not for distribution)",
                       "developer-id-signed, NOT notarised"):
            with self.subTest(result=result):
                self.assertIn(result, script)
                self.assertIn(f"RESULT: {result}", releasing)

    def test_checklist_names_real_files(self):
        releasing = flat(text("docs/RELEASING.md"))
        for path in ("lobster_roll/__init__.py", "firmware/CMakeLists.txt", "lobster_roll/device/protocol.py",
                     "firmware/components/protocol/include/protocol.h", "packaging/build.sh",
                     "packaging/build_lobster_roll.sh", "packaging/check_bundle.py", "packaging/check_simulator.py"):
            with self.subTest(path=path):
                self.assertIn(path, releasing)
                self.assertTrue((REPO / path).exists(), path)

    def test_protocol_versions_agree(self):
        from lobster_roll.device.protocol import PROTOCOL
        header = text("firmware/components/protocol/include/protocol.h")
        self.assertIn(f'#define PROTO_VERSION "{PROTOCOL}"', header)
        self.assertIn(f"This document is **{PROTOCOL}**", text("protocol/SPEC.md"))


class ContributingTest(unittest.TestCase):
    def test_names_the_tools_that_exist(self):
        contributing = flat(text("CONTRIBUTING.md"))
        for path in ("tools/run_e2e.sh", "tools/check_hooks.py", "tools/run_qemu.sh", "tools/check_vcd.py",
                     "run-lobster-roll-sim.command", "run-robolobster-sim.command", "docs/SIMULATOR.md"):
            with self.subTest(path=path):
                self.assertIn(path, contributing)
                self.assertTrue((REPO / path).exists(), path)
        for words in ("LOBSTER_ROLL_SIMULATE=1", "python -m lobster_roll.sim --tcp 5555", "--gui", "control port",
                      "tests/lr_tests/", "GPLv3"):
            with self.subTest(words=words):
                self.assertIn(words, contributing)


if __name__ == "__main__":
    unittest.main()
