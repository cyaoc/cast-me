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
UNRELATED = "01a2c999-0000-7000-8000-000000000003"

CODEX = r'''#!/usr/bin/env python3
"""Stand-in for codex 0.180.0. Logs its arguments, then plays plan.json: hook events go through the
hook commands it was given, as in the interface. played.jsonl keeps each answer and the files then."""
import json, os, re, signal, subprocess, sys
from pathlib import Path

args, lab = sys.argv[1:], Path(os.environ["LAB"])
images = Path(os.environ["CODEX_HOME"]) / "generated_images"
sessions = Path(os.environ["CODEX_HOME"]) / "sessions"  # one file each, holding the id it was forked from
with (lab / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(args) + "\n")
if args[0] == "delete":
    saved = sessions / f"rollout-{args[-1]}.jsonl"
    if not saved.exists() or args[-1] in [other.read_text() for other in sessions.iterdir()]:
        sys.exit("Error: failed to delete session")
    saved.unlink()
    sys.exit()
hooks = dict(re.fullmatch(r'hooks\.(\w+)=\[\{hooks=\[\{type="command",command=(".*")\}\]\}\]', arg).groups()
             for arg in args if arg.startswith("hooks."))
out = Path(args[args.index("-C") + 1])
for name, *detail in json.loads((lab / "plan.json").read_text()):
    if name == "ctrl-c":
        os.kill(os.getppid(), signal.SIGINT)
    elif name == "exit":
        sys.exit(detail[0])
    elif name == "image":
        (images / detail[0]).mkdir(parents=True, exist_ok=True)
        (images / detail[0] / detail[1]).write_bytes((lab / "generated.png").read_bytes()[:(detail + [None])[2]])
    elif name == "/delete":
        (sessions / f"rollout-{detail[0]}.jsonl").unlink()
    else:
        event = {"hook_event_name": name, "session_id": detail[0], "cwd": str(out)}
        if name == "SessionStart":
            event["source"] = detail[1]
            if detail[1] not in ("resume", "compact"):
                (sessions / f"rollout-{detail[0]}.jsonl").write_text("".join(detail[2:]))
        if name in hooks:
            ran = subprocess.run(json.loads(hooks[name]), shell=True, input=json.dumps(event),
                                 capture_output=True, text=True)
            with (lab / "played.jsonl").open("a") as played:
                played.write(json.dumps({
                    "event": name, "answer": json.loads(ran.stdout or "{}"), "error": ran.stderr,
                    "files": sorted(path.name for path in out.iterdir()),
                    "originals": sorted(path.name for path in images.rglob("*.png"))}) + "\n")
'''


def turn(thread_id, source=None, images=()):
    """One message and its answer; `source` is set when it is the first since the session was opened."""
    return [*([["SessionStart", thread_id, source]] if source else []), ["UserPromptSubmit", thread_id],
            *(["image", thread_id, name] for name in images), ["Stop", thread_id]]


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
        self.repo, self.home = self.lab / "my repo", self.lab / "codex-home"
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
        (self.home / "sessions").mkdir()
        self.plan(*turn(FIRST, "startup"))

    def plan(self, *steps):
        """What happens in the interface the next time it opens."""
        (self.lab / "plan.json").write_text(json.dumps(steps))

    def cast_me(self, *args):
        env = {"PATH": f"{self.lab / 'bin'}:{os.environ['PATH']}", "HOME": str(self.lab),
               "CODEX_HOME": str(self.home), "LAB": str(self.lab), "PYTHONDONTWRITEBYTECODE": "1"}
        done = subprocess.run([sys.executable, str(self.repo / "scripts" / "cast_me.py"), *map(str, args)],
                              stdin=subprocess.DEVNULL, env=env, cwd=self.lab, capture_output=True, text=True)
        self.assertEqual([step["error"] for step in self.log("played.jsonl") if step["error"]], [])
        return done

    def log(self, name):
        log = self.lab / name
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def calls(self):
        return self.log("calls.jsonl")

    def codex_session(self, thread_id, forked_from=""):
        saved = self.home / "sessions" / f"rollout-{thread_id}.jsonl"
        saved.write_text(forked_from)
        return saved

    def saved_sessions(self):
        return sorted(path.stem[len("rollout-"):] for path in (self.home / "sessions").iterdir())

    def played(self, event):
        return [step for step in self.log("played.jsonl") if step["event"] == event]

    def session(self, name, *ids, age=0):
        """A session left by an earlier run, last used `age` seconds ago."""
        out = self.output / name
        out.mkdir(parents=True)
        (out / "input-1.jpg").write_bytes(b"a photo")
        (out / "exec-old.png").write_bytes(CLEAN_PNG)
        record = out / ".cast-me-session"
        record.write_text("".join(f"{thread_id}\n" for thread_id in ids))
        for thread_id in ids:
            if "/" not in thread_id:
                self.codex_session(thread_id)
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

    def test_sessions_open_in_codexs_own_interface(self):
        self.cast_me(self.photo, "头像")
        self.cast_me()
        for call in self.calls():
            self.assertNotIn("exec", call)
            self.assertIn("--no-daemon", call)
            self.assertEqual(call[call.index("-a") + 1], "never")
            self.assertIn('history.persistence="none"', call)
            self.assertIn(f'projects={{"{call[call.index("-C") + 1]}"={{trust_level="trusted"}}}}', call)
        self.assertEqual(self.calls()[1][-2:], ["resume", FIRST])

    def test_every_run_is_isolated_from_the_users_own_codex_setup(self):
        self.cast_me(self.photo, "头像")
        self.cast_me()
        self.assertEqual(len(self.calls()), 2)
        for call in self.calls():
            for setting in ("skills.include_instructions=false", "project_doc_max_bytes=0",
                            "memories.generate_memories=false", 'sandbox_mode="read-only"'):
                self.assertIn(setting, call)
            self.assertEqual(call[call.index("--disable") + 1], "memories")

    def test_effort_defaults_to_low_and_the_users_codex_settings_stay_untouched(self):
        self.cast_me(self.photo, "头像")
        [out] = self.output.iterdir()
        self.assertEqual((out / ".codex" / "config.toml").read_text(), 'model_reasoning_effort = "low"\n')
        self.cast_me()
        self.assertEqual(len(self.calls()), 2)
        for call in self.calls():
            self.assertFalse([arg for arg in call if arg.startswith("model") or arg in ("-m", "--model", "--profile")])
        self.assertEqual([path.name for path in self.home.iterdir()], ["sessions"])  # the script adds nothing

    def test_codex_settings_a_folder_already_has_are_left_alone(self):
        out = self.lab / "mine"
        (out / ".codex").mkdir(parents=True)
        (out / ".codex" / "config.toml").write_text('model_reasoning_effort = "high"\n')
        self.cast_me("--out", out, self.photo, "头像")
        self.assertEqual(self.cast_me("--forget", out).returncode, 0)
        self.assertEqual((out / ".codex" / "config.toml").read_text(), 'model_reasoning_effort = "high"\n')

    def test_hook_commands_never_change_so_codex_asks_about_them_only_once(self):
        self.cast_me(self.photo, "头像")
        self.plan(*turn(SECOND, "startup"))
        self.cast_me("--out", self.lab / "elsewhere", self.photo, "头像")
        first, second = ([arg for arg in call if arg.startswith("hooks.")] for call in self.calls())
        self.assertEqual(len(first), 4)
        self.assertEqual(first, second)

    def test_declined_hooks_are_reported_instead_of_a_saved_session(self):
        self.plan()
        done = self.cast_me(self.photo, "头像")
        self.assertEqual(done.returncode, 1)
        self.assertIn("Trust all and continue", done.stderr)
        self.assertNotIn("continue with", done.stderr)

    def test_ctrl_c_while_codex_is_closing_does_not_skip_the_cleanup(self):
        self.plan(*turn(FIRST, "startup"), ["image", FIRST, "exec-1.png"], ["ctrl-c"])
        done = self.cast_me(self.photo, "头像")
        [out] = self.output.iterdir()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((out / "exec-1.png").read_bytes(), CLEAN_PNG)
        self.assertFalse((self.home / "generated_images" / FIRST).exists())

    def test_codexs_exit_code_is_passed_on(self):
        self.plan(*turn(FIRST, "startup"), ["exit", 3])
        self.assertEqual(self.cast_me(self.photo, "头像").returncode, 3)

    def test_generated_images_end_up_in_the_session_folder_without_c2pa(self):
        self.plan(*turn(FIRST, "startup", ["exec-1.png", "exec-2.png"]))
        self.cast_me(self.photo, "头像")
        [out] = self.output.iterdir()
        self.assertEqual((out / "exec-1.png").read_bytes(), CLEAN_PNG)
        self.assertEqual((out / "exec-2.png").read_bytes(), CLEAN_PNG)
        self.assertFalse((self.home / "generated_images" / FIRST).exists())

    def test_after_each_turn_new_images_are_copied_and_announced_while_the_originals_stay(self):
        self.plan(*turn(FIRST, "startup", ["exec-1.png"]), *turn(FIRST))
        self.cast_me(self.photo, "头像")
        [out] = self.output.iterdir()
        made_one, made_none = self.played("Stop")
        self.assertEqual(made_one["answer"], {"systemMessage": f"saved {out / 'exec-1.png'}"})
        self.assertIn("exec-1.png", made_one["files"])
        self.assertEqual(made_one["originals"], ["exec-1.png"])  # the open interface links to it
        self.assertEqual(made_none["answer"], {})

    def test_an_image_from_an_interrupted_turn_is_saved_right_away(self):
        self.plan(["SessionStart", FIRST, "startup"], ["UserPromptSubmit", FIRST],
                  ["image", FIRST, "exec-1.png"], ["Interrupt", FIRST])
        self.cast_me(self.photo, "头像")
        [interrupted] = self.played("Interrupt")
        self.assertIn("exec-1.png", interrupted["files"])

    def test_every_message_tells_the_model_where_the_files_are(self):
        self.plan(*turn(FIRST, "startup"), *turn(FIRST))
        self.cast_me(self.photo, "头像")
        [out] = self.output.iterdir()
        messages = self.played("UserPromptSubmit")
        self.assertEqual(len(messages), 2)
        for message in messages:
            self.assertEqual(list(message["answer"]), ["hookSpecificOutput"])  # nothing shown to the user
            note = message["answer"]["hookSpecificOutput"]
            self.assertEqual(note["hookEventName"], "UserPromptSubmit")
            self.assertIn(f"{out}/", note["additionalContext"])
            self.assertIn(str(self.repo / "skills" / "cast-me"), note["additionalContext"])

    def test_an_image_that_cannot_be_scrubbed_is_still_saved(self):
        (self.lab / "generated.png").write_bytes(b"not really a png")
        self.plan(*turn(FIRST, "startup", ["exec-1.png"]))
        done = self.cast_me(self.photo, "头像")
        [out] = self.output.iterdir()
        self.assertEqual((out / "exec-1.png").read_bytes(), b"not really a png")
        self.assertIn("C2PA removal failed", done.stderr)

    def test_an_image_still_being_written_is_not_saved_half(self):
        # a message sent while Codex works runs the hook in the middle of the turn
        self.plan(["SessionStart", FIRST, "startup"], ["UserPromptSubmit", FIRST], ["image", FIRST, "exec-1.png", 40],
                  ["UserPromptSubmit", FIRST], ["image", FIRST, "exec-1.png"], ["Stop", FIRST])
        self.cast_me(self.photo, "头像")
        [out] = self.output.iterdir()
        self.assertEqual((out / "exec-1.png").read_bytes(), CLEAN_PNG)
        self.assertEqual([path.name for path in out.glob(".exec*")], [])

    def test_without_arguments_the_most_recently_used_session_continues(self):
        self.session("older", FIRST, age=60)
        self.session("newer", SECOND)
        self.cast_me()
        [call] = self.calls()
        self.assertEqual(call[-2:], ["resume", SECOND])

    def test_continuing_an_older_session_makes_it_the_most_recent(self):
        older = self.session("older", FIRST, age=60)
        self.session("newer", SECOND, age=30)
        self.cast_me("--out", older)
        self.cast_me()
        self.assertEqual([FIRST in call for call in self.calls()], [True, True])

    def test_a_conversation_forked_inside_the_interface_belongs_to_the_session(self):
        self.plan(*turn(FIRST, "startup"), ["SessionStart", SECOND, "fork", FIRST], *turn(SECOND))
        self.cast_me(self.photo, "头像")
        self.cast_me()
        self.assertEqual(self.calls()[1][-2:], ["resume", SECOND])
        done = self.cast_me("--forget")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.saved_sessions(), [])

    def test_returning_to_an_earlier_conversation_makes_it_the_one_to_continue(self):
        self.plan(*turn(FIRST, "startup"), *turn(SECOND, "clear"), *turn(FIRST, "resume"))
        self.cast_me(self.photo, "头像")
        self.cast_me()
        self.assertEqual(self.calls()[1][-2:], ["resume", FIRST])
        self.cast_me("--forget")
        self.assertEqual(self.saved_sessions(), [])

    def test_the_conversation_last_written_to_is_the_one_to_continue(self):
        fork = [["SessionStart", SECOND, "fork", FIRST], ["UserPromptSubmit", SECOND]]
        # Codex does not report a new start for a conversation it still has in memory
        for steps, last in ((fork + [["Stop", SECOND], *turn(FIRST)], FIRST),
                            (fork + [["Stop", FIRST]], SECOND)):  # FIRST only finished in the background
            with self.subTest(last=last):
                out = self.lab / last
                self.plan(*turn(FIRST, "startup"), *steps)
                self.cast_me("--out", out, self.photo, "头像")
                self.cast_me("--out", out)
                self.assertEqual(self.calls()[-1][-2:], ["resume", last])

    def test_an_unrelated_session_opened_inside_the_interface_is_left_alone(self):
        self.codex_session(UNRELATED)
        # after Codex compacts a long session, it reports one more start
        self.plan(*turn(FIRST, "startup"), *turn(UNRELATED, "resume", ["exec-unrelated.png"]),
                  ["SessionStart", UNRELATED, "compact"], *turn(UNRELATED))
        self.cast_me(self.photo, "头像")
        [out] = self.output.iterdir()
        self.assertEqual([step["answer"] for step in self.played("UserPromptSubmit")[1:]], [{}, {}])
        self.assertFalse((out / "exec-unrelated.png").exists())
        self.assertTrue((self.home / "generated_images" / UNRELATED / "exec-unrelated.png").exists())
        self.cast_me("--forget")
        self.assertEqual(self.saved_sessions(), [UNRELATED])

    def test_forget_can_be_repeated_after_codex_refused_one_conversation(self):
        out = self.session("a", FIRST, SECOND)
        fork = self.codex_session("a-fork-elsewhere", forked_from=FIRST)
        self.assertEqual(self.cast_me("--forget").returncode, 1)
        self.assertTrue((out / "input-1.jpg").exists())
        fork.unlink()
        done = self.cast_me("--forget")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.saved_sessions(), [])

    def test_a_conversation_deleted_inside_the_interface_does_not_block_the_others(self):
        self.plan(*turn(FIRST, "startup"), *turn(SECOND, "startup"), ["/delete", SECOND])
        self.cast_me(self.photo, "头像")
        [out] = self.output.iterdir()
        self.plan(*turn(FIRST, "resume"))
        self.cast_me()
        self.assertEqual(self.calls()[1][-2:], ["resume", FIRST])
        done = self.cast_me("--forget")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.saved_sessions(), [])
        self.assertEqual(list(out.iterdir()), [])

    def test_forget_deletes_codex_records_and_photo_copies_but_keeps_results(self):
        out = self.session("20270101-120000", FIRST)
        done = self.cast_me("--forget")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.calls(), [["delete", "--force", FIRST]])
        self.assertEqual([path.name for path in out.iterdir()], ["exec-old.png"])

    def test_forget_first_saves_an_image_that_only_codex_has(self):
        out = self.session("closed-mid-turn", FIRST)
        folder = self.home / "generated_images" / FIRST
        folder.mkdir(parents=True)
        (folder / "exec-1.png").write_bytes(GENERATED_PNG)
        self.cast_me("--forget")
        self.assertEqual((out / "exec-1.png").read_bytes(), CLEAN_PNG)
        self.assertFalse(folder.exists())

    def test_forget_takes_a_session_name(self):
        older, newer = self.session("older", FIRST, age=60), self.session("newer", SECOND)
        self.cast_me("--forget", "older")
        self.assertEqual(self.calls(), [["delete", "--force", FIRST]])
        self.assertFalse((older / "input-1.jpg").exists())
        self.assertTrue((newer / "input-1.jpg").exists())

    def test_forget_all_cleans_every_session_and_reports_the_one_that_failed(self):
        kept, cleaned = self.session("a", FIRST), self.session("b", SECOND)
        self.codex_session("a-fork-elsewhere", forked_from=FIRST)  # Codex keeps a session that has forks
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
