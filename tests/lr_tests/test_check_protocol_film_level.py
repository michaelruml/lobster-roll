"""tools/check_protocol_film_level.py passes the repository's protocol files, and fails on a hardware
word outside an `internal` fence."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(REPO, "tools", "check_protocol_film_level.py")


def _load():
    spec = importlib.util.spec_from_file_location("check_protocol_film_level", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CheckProtocolFilmLevelTest(unittest.TestCase):
    def setUp(self):
        self.mod = _load()

    def test_the_repository_is_film_level(self):
        self.assertEqual(self.mod.check(), [])
        result = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_named_files_are_checked(self):
        files = {p.relative_to(self.mod.REPO).as_posix() for pattern in self.mod.FILES
                 for p in self.mod.REPO.glob(pattern)}
        for name in ("protocol/SPEC.md", "protocol/schema/request.schema.json",
                     "protocol/schema/reply.schema.json", "protocol/schema/event.schema.json",
                     "lobster_roll/device/protocol.py"):
            with self.subTest(name):
                self.assertIn(name, files)

    def test_spec_keeps_the_coil_rule_in_an_internal_note(self):
        with open(os.path.join(REPO, "protocol", "SPEC.md"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("coil", text)  # the safety rule is still there, only fenced
        self.assertEqual(self.mod.scan(text, "SPEC.md"), [])

    def test_every_word_is_caught(self):
        for word in ("motor", "Motors", "nip", "nips", "coil", "GPIO", "gpio", "left", "Right"):
            with self.subTest(word):
                self.assertEqual(self.mod.scan(f"the {word} turns\n", "f.md"),
                                 [f"f.md:1: '{word}' outside an internal note"])

    def test_words_inside_names_are_caught(self):
        for name, word in (("left_speed", "left"), ("MOTOR_A", "MOTOR"), ("nipCount", "nip"), ("rightNip", "right")):
            with self.subTest(name):
                self.assertIn(f"f.py:1: '{word}' outside an internal note", self.mod.scan(f"{name} = 1\n", "f.py"))

    def test_words_inside_other_words_pass(self):
        text = "copyright, snipped, leftover, motorway-free, coiled, unipolar\n"
        self.assertEqual(self.mod.scan(text, "f.md"), [])

    def test_internal_fence_hides_its_words(self):
        for fence in ("```", "~~~", "````"):
            with self.subTest(fence):
                text = f"film\n{fence}internal\nInternal: the left nip's coils.\n{fence}\nfilm\n"
                self.assertEqual(self.mod.scan(text, "f.md"), [])

    def test_info_string_is_case_insensitive(self):
        self.assertEqual(self.mod.scan("``` Internal\nthe motor\n```\n", "f.md"), [])

    def test_other_fences_are_checked(self):
        text = 'film\n```json\n{"cmd": "move", "nip": 1}\n```\n'
        self.assertEqual(self.mod.scan(text, "f.md"), ["f.md:3: 'nip' outside an internal note"])

    def test_words_after_the_internal_note_are_checked(self):
        text = "```internal\nthe motor\n```\nthe right side\n"
        self.assertEqual(self.mod.scan(text, "f.md"), ["f.md:4: 'right' outside an internal note"])

    def test_shorter_fence_does_not_close_a_longer_one(self):
        text = "````internal\n```\nthe motor\n````\n"
        self.assertEqual(self.mod.scan(text, "f.md"), [])

    def test_unclosed_internal_note_fails(self):
        problems = self.mod.scan("film\n```internal\nthe motor\n", "f.md")
        self.assertEqual(problems, ["f.md:2: internal note is never closed"])

    def test_python_and_json_are_checked(self):
        self.assertEqual(self.mod.scan('MOTOR_A = 1  # the "left" one\n', "p.py"),
                         ["p.py:1: 'MOTOR' outside an internal note", "p.py:1: 'left' outside an internal note"])

    def test_missing_file_fails(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(self.mod.check(root, ("protocol/SPEC.md",)), ["protocol/SPEC.md: no such file"])

    def test_check_reports_file_and_line(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "protocol"))
            with open(os.path.join(root, "protocol", "SPEC.md"), "w", encoding="utf-8") as f:
                f.write("# Spec\n\nThe GPIO pins.\n")
            self.assertEqual(self.mod.check(root, ("protocol/*.md",)),
                             ["protocol/SPEC.md:3: 'GPIO' outside an internal note"])


if __name__ == "__main__":
    unittest.main()
