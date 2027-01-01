#!/usr/bin/env python3
"""Tests for cast_me.py. They run the script against a stand-in `codex`, in a temporary copy of the
repo with a temporary CODEX_HOME, so no quota is spent and no real session is touched.

  python3 scripts/test_cast_me.py
"""

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
FIRST = "01a2d000-0000-7000-8000-000000000001"
SECOND = "01a2d111-0000-7000-8000-000000000002"

CODEX = r'''#!/usr/bin/env python3
"""Stand-in for codex: logs its arguments and plays one turn as described in plan.json."""
import json, os, sys
from pathlib import Path

args, lab = sys.argv[1:], Path(os.environ["LAB"])
with (lab / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(args) + "\n")
plan = json.loads((lab / "plan.json").read_text())
if args[0] == "delete":
    sys.exit(args[-1] in plan["undeletable"])
thread_id = args[args.index("--") + 1] if "resume" in args else plan["new_id"]
folder = Path(os.environ["CODEX_HOME"]) / "generated_images" / thread_id
folder.mkdir(parents=True, exist_ok=True)
for name in plan["images"]:
    (folder / name).write_bytes((lab / "generated.png").read_bytes())
print(json.dumps({"type": "thread.started", "thread_id": thread_id}))
'''


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


CLEAN_PNG = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
             + chunk(b"IDAT", zlib.compress(b"\0\0\0\0")) + chunk(b"IEND", b""))
# as Codex saves it: the same image with a C2PA manifest before the pixels
GENERATED_PNG = CLEAN_PNG.replace(chunk(b"IDAT", zlib.compress(b"\0\0\0\0")),
                                  chunk(b"caBX", b"who made this") + chunk(b"IDAT", zlib.compress(b"\0\0\0\0")))


class CastMe(unittest.TestCase):
    def setUp(self):
        self.lab = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.lab)
        self.repo, self.home = self.lab / "repo", self.lab / "codex-home"
        self.output = self.repo / "output"
        self.home.mkdir()
        shutil.copytree(SCRIPTS, self.repo / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        skill = self.repo / "skills" / "cast-me"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("SKILL: 一次问一个问题\n", encoding="utf-8")
        codex = self.lab / "bin" / "codex"
        codex.parent.mkdir()
        codex.write_text(CODEX)
        codex.chmod(0o755)
        (self.lab / "generated.png").write_bytes(GENERATED_PNG)
        self.photo = self.lab / "Me.JPG"
        self.photo.write_bytes(b"a photo")
        self.plan()

    def plan(self, new_id=FIRST, images=(), undeletable=()):
        (self.lab / "plan.json").write_text(json.dumps(
            {"new_id": new_id, "images": images, "undeletable": undeletable}))

    def cast_me(self, *args, answer=""):
        env = {"PATH": f"{self.lab / 'bin'}:{os.environ['PATH']}", "HOME": str(self.lab),
               "CODEX_HOME": str(self.home), "LAB": str(self.lab), "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run([sys.executable, str(self.repo / "scripts" / "cast_me.py"), *map(str, args)],
                              input=answer, env=env, cwd=self.lab, capture_output=True, text=True)

    def calls(self):
        log = self.lab / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def session(self, name, *ids, age=0):
        """A session left by an earlier run, last used `age` seconds ago."""
        out = self.output / name
        out.mkdir(parents=True)
        (out / "input-1.jpg").write_bytes(b"a photo")
        (out / "exec-old.png").write_bytes(CLEAN_PNG)
        record = out / ".cast-me-session"
        record.write_text("".join(f"{thread_id}\n" for thread_id in ids))
        used = record.stat().st_mtime - age
        os.utime(record, (used, used))
        return out

    def test_new_session_hands_codex_photo_copies_the_request_and_the_skill(self):
        second = self.lab / "side.png"
        second.write_bytes(b"another photo")
        done = self.cast_me(self.photo, second, "做一张社交头像")
        self.assertEqual(done.returncode, 0, done.stderr)
        [out] = self.output.iterdir()
        self.assertEqual((out / "input-1.jpg").read_bytes(), b"a photo")
        self.assertEqual((out / "input-2.png").read_bytes(), b"another photo")
        self.assertEqual((out / ".cast-me-session").read_text().split(), [FIRST])
        [call] = self.calls()
        self.assertEqual(call[-6:], ["-i", str(out / "input-1.jpg"), "-i", str(out / "input-2.png"),
                                     "--", "做一张社交头像"])
        self.assertEqual(call[call.index("-C") + 1], str(out))
        self.assertTrue(any(arg.startswith("developer_instructions=") and "SKILL: 一次问一个问题" in arg
                            for arg in call))

    def test_every_run_is_isolated_from_the_users_own_codex_setup(self):
        self.cast_me(self.photo, "头像")
        self.cast_me(answer="A\n")
        self.assertEqual(len(self.calls()), 2)
        for call in self.calls():
            for setting in ("skills.include_instructions=false", "project_doc_max_bytes=0",
                            "memories.use_memories=false", "memories.generate_memories=false",
                            'sandbox_mode="read-only"'):
                self.assertIn(setting, call)

    def test_generated_images_end_up_in_the_session_folder_without_c2pa(self):
        self.plan(images=["exec-1.png", "exec-2.png"])
        self.cast_me(self.photo, "头像")
        [out] = self.output.iterdir()
        self.assertEqual((out / "exec-1.png").read_bytes(), CLEAN_PNG)
        self.assertEqual((out / "exec-2.png").read_bytes(), CLEAN_PNG)
        self.assertFalse((self.home / "generated_images" / FIRST).exists())

    def test_an_image_that_cannot_be_scrubbed_is_still_saved(self):
        (self.lab / "generated.png").write_bytes(b"not really a png")
        self.plan(images=["exec-1.png"])
        done = self.cast_me(self.photo, "头像")
        [out] = self.output.iterdir()
        self.assertEqual((out / "exec-1.png").read_bytes(), b"not really a png")
        self.assertIn("C2PA removal failed", done.stdout + done.stderr)

    def test_without_arguments_the_most_recently_used_session_continues(self):
        self.session("older", FIRST, age=60)
        self.session("newer", SECOND)
        self.cast_me(answer="A\n")
        [call] = self.calls()
        self.assertIn("resume", call)
        self.assertIn(SECOND, call)

    def test_continuing_an_older_session_makes_it_the_most_recent(self):
        older = self.session("older", FIRST, age=60)
        self.session("newer", SECOND, age=30)
        self.cast_me("--out", older, answer="A\n")
        self.cast_me(answer="A\n")
        self.assertEqual([FIRST in call for call in self.calls()], [True, True])

    def test_forget_deletes_codex_records_and_photo_copies_but_keeps_results(self):
        out = self.session("20270101-120000", FIRST)
        done = self.cast_me("--forget")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.calls(), [["delete", "--force", FIRST]])
        self.assertEqual([path.name for path in out.iterdir()], ["exec-old.png"])

    def test_forget_takes_a_session_name(self):
        older, newer = self.session("older", FIRST, age=60), self.session("newer", SECOND)
        self.cast_me("--forget", "older")
        self.assertEqual(self.calls(), [["delete", "--force", FIRST]])
        self.assertFalse((older / "input-1.jpg").exists())
        self.assertTrue((newer / "input-1.jpg").exists())

    def test_forget_all_cleans_every_session_and_reports_the_one_that_failed(self):
        kept, cleaned = self.session("a", FIRST), self.session("b", SECOND)
        self.plan(undeletable=[FIRST])
        done = self.cast_me("--forget", "--all")
        self.assertEqual(done.returncode, 1)
        self.assertIn(str(kept), done.stderr)
        self.assertTrue((kept / "input-1.jpg").exists())
        self.assertEqual((kept / ".cast-me-session").read_text().split(), [FIRST])
        self.assertEqual([path.name for path in cleaned.iterdir()], ["exec-old.png"])

    def test_one_bad_record_stops_forget_all_before_anything_is_deleted(self):
        self.session("a", FIRST)
        self.session("b", "../../somewhere")
        self.assertEqual(self.cast_me("--forget", "--all").returncode, 1)
        self.assertEqual(self.calls(), [])

    def test_bad_input_never_reaches_codex(self):
        used = self.session("used", FIRST)
        for args in ((self.photo,), ("missing.jpg", "头像"), ("--out", used, self.photo, "头像"),
                     ("--all",), ("--forget", "no-such-session"), ("--forget", "used", "--out", used)):
            with self.subTest(args=args):
                self.assertEqual(self.cast_me(*args).returncode, 2)
        self.assertEqual(self.calls(), [])

    def test_continuing_needs_an_earlier_session(self):
        self.assertEqual(self.cast_me().returncode, 2)
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
