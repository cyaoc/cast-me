#!/usr/bin/env python3
"""Open the cast-me skill in Codex's own terminal interface.

Usage:
  scripts/cast_me.py IMAGE [IMAGE ...] "request"   start a session in output/<time>/ of this repo
  scripts/cast_me.py                               continue the most recently used session
  scripts/cast_me.py --forget [SESSION]            delete a session's Codex records and input copies
                                                   (SESSION: folder name under output/; default: most recent)
  scripts/cast_me.py --forget --all                the same for every session under output/
Add `--out DIR` to start or continue a session in a specific directory instead.

Each session directory is self-contained: the input photos are copied in as input-N,
results land beside them, and DIR/.cast-me-session holds the Codex session ids.
DIR/.codex/config.toml makes new conversations there start at low reasoning effort.
SKILL.md is read when a session starts; references/ is read live.

Typing, interrupting, rewinding and the model are Codex's own. The script reaches into the open
interface only through Codex hooks, which Codex asks to approve once: they record the session id,
copy new PNGs from $CODEX_HOME/generated_images into DIR without C2PA/XMP, and tell the model
where the files are. Codex's originals are deleted when the interface closes.
"""

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from strip_png_c2pa import PngError, strip_png_c2pa

SKILL_DIR = Path(__file__).resolve().parent.parent / "skills" / "cast-me"
CODEX_HOME = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
DEFAULT_ROOT = Path(__file__).resolve().parent.parent / "output"
SESSION_FILE = ".cast-me-session"
SESSION_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# When Codex calls hook(). Stop does not cover an interrupted turn.
HOOKS = ("SessionStart", "UserPromptSubmit", "Interrupt", "Stop")
# Repeated on every launch because these settings are not stored with the session.
CONFIG = [
    "-c", "skills.include_instructions=false",  # keep installed skills out of the run
    "-c", "project_doc_max_bytes=0",  # keep project AGENTS.md files out of the run
    "--disable", "memories",  # keep saved memories out of the run; it does not replace the next line
    "-c", "memories.generate_memories=false",  # photos must not leak into long-term memory
    "-c", 'sandbox_mode="read-only"',
    "-c", 'history.persistence="none"',  # --forget cannot clean Codex's global prompt history
]
# Written to each session folder: passed by -c, Codex shows a warning every time.
EFFORT_FILE = ".codex/config.toml"
EFFORT = 'model_reasoning_effort = "low"\n'
MOVED_NOTE = (
    "[host] This session's files are in {out}/ with unchanged filenames: the input photos "
    "(input-N) and every image from earlier turns. Reference them there, not at older paths "
    "or under $CODEX_HOME/generated_images. An image made in this turn is copied there when it ends. "
    "The cast-me skill's root is {skill}."
)


def instructions():
    return (
        f"You are running the cast-me skill below. Its root is {SKILL_DIR}; "
        "resolve every `references/...` path against it.\n"
        "The user answers in a terminal between turns. Generate with the built-in image_gen tool "
        "and leave the files where it saves them; the host collects them.\n\n"
        + (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    )


def toml(text):
    return json.dumps(text, ensure_ascii=False)  # valid as a TOML basic string


def launch(out, *codex_args):
    """Open Codex on the session folder and return its exit code once it closes."""
    effort = out / EFFORT_FILE
    if not effort.exists():
        effort.parent.mkdir(exist_ok=True)
        effort.write_text(EFFORT)
    # the same for every session: Codex asks for approval again when the command changes
    command = toml(f"{shlex.quote(str(Path(__file__).resolve()))} --hook")
    settings = [
        "developer_instructions=" + toml(instructions()),
        # skips the "trust this folder?" screen and lets Codex read EFFORT_FILE
        f'projects={{{toml(str(out.resolve()))}={{trust_level="trusted"}}}}',
        *(f'hooks.{event}=[{{hooks=[{{type="command",command={command}}}]}}]' for event in HOOKS),
    ]
    proc = subprocess.Popen(
        ["codex", "--no-daemon", "-C", str(out), "-a", "never", *CONFIG,
         *(arg for setting in settings for arg in ("-c", setting)), *codex_args],
        env={**os.environ, "CAST_ME_OUT": str(out)})
    # Ctrl-C is Codex's; one press too many while it closes must not skip the cleanup
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    return proc.wait()


def hook():
    """Run by Codex at each of HOOKS: the event comes in on stdin, the answer goes out on stdout."""
    event = json.load(sys.stdin.buffer)
    kind = event["hook_event_name"]
    out = Path(os.environ["CAST_ME_OUT"])
    ids, current = session_ids(out), event["session_id"]
    if current not in ids and event.get("source") not in ("startup", "clear", "fork"):
        return  # /resume inside Codex can open any session, and --forget must never reach that one
    if kind in ("SessionStart", "UserPromptSubmit") and ids[-1:] != [current]:
        with (out / SESSION_FILE).open("a") as record:
            record.write(current + "\n")
    answer = {}
    saved = collect(out)
    if saved:
        answer["systemMessage"] = "\n".join(f"saved {path}" for path in saved)
    if kind == "UserPromptSubmit":
        answer["hookSpecificOutput"] = {
            "hookEventName": kind, "additionalContext": MOVED_NOTE.format(out=out, skill=SKILL_DIR)}
    if answer:
        print(json.dumps(answer))


def collect(out, closed=False):
    """Copy new images into `out` without C2PA/XMP and return the copies.

    Codex's originals stay until its interface has `closed`, because it links to them.
    """
    saved = []
    for thread_id in session_ids(out):
        folder = CODEX_HOME / "generated_images" / thread_id
        for src in sorted(folder.glob("*.png")):
            dst = out / src.name
            if not dst.exists():
                # a hook stopped halfway must not leave a broken file under the real name
                part = out / f".{src.name}"
                shutil.copy2(src, part)
                try:
                    strip_png_c2pa(part)
                    saved.append(dst)
                except (OSError, PngError) as error:
                    if not closed:  # Codex may still be writing it: leave it for the next hook
                        part.unlink()
                        continue
                    # keep the image; only the scrub failed
                    print(f"saved {dst} but C2PA removal failed: {error}", file=sys.stderr)
                part.replace(dst)
            if closed:
                src.unlink()
        if closed:
            try:
                folder.rmdir()
            except OSError:
                pass
    return saved


def session_ids(out):
    """The folder's Codex session ids, the one to continue last. /new, /clear and /fork add more."""
    record = out / SESSION_FILE
    if not record.is_file():
        return []
    ids = record.read_text().split()
    # an id becomes part of a deleted path
    if not ids or not all(SESSION_ID.fullmatch(thread_id) for thread_id in ids):
        sys.exit(f"{record} does not hold session ids")
    return list(dict.fromkeys(reversed(ids)))[::-1]  # switching back repeats an id: its last place counts


def kept(thread_id):
    """Whether Codex still has this session: /delete inside the interface removes it for good."""
    # shortcut: looks for Codex's session file by name, switch to a Codex command once one can tell
    return any(CODEX_HOME.glob(f"*sessions/**/*{thread_id}*"))


def forget(out):
    """Delete the session's Codex records and input photo copies; keep generated images."""
    collect(out, closed=True)  # a window closed mid-turn leaves images with Codex only
    # newest first (ids sort by creation time): Codex refuses to delete a session that has forks
    for thread_id in sorted(session_ids(out), reverse=True):
        proc = subprocess.run(["codex", "delete", "--force", thread_id],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if proc.returncode and kept(thread_id):  # it also fails when there is nothing left to delete
            print(f"{out}: codex delete failed, session kept:\n{proc.stderr[-2000:]}", file=sys.stderr)
            return False
        shutil.rmtree(CODEX_HOME / "generated_images" / thread_id, ignore_errors=True)
    for photo in out.glob("input-[0-9]*"):
        photo.unlink()
    effort = out / EFFORT_FILE
    if effort.is_file() and effort.read_text() == EFFORT:  # --out may name a folder with its own settings
        effort.unlink()
        if not any(effort.parent.iterdir()):
            effort.parent.rmdir()
    (out / SESSION_FILE).unlink()
    print(f"cleaned {out}: Codex records and input photos deleted, generated images kept")
    return True


def main():
    parser = argparse.ArgumentParser(
        description="Open cast-me in Codex.",
        usage="%(prog)s [--out DIR] [IMAGE ... REQUEST] | --forget [SESSION | --all]",
    )
    parser.add_argument("--out", type=Path,
                        help=f"session directory (default: new or most recent under {DEFAULT_ROOT})")
    parser.add_argument("--forget", nargs="?", const="", metavar="SESSION",
                        help="delete a session's Codex records and input photo copies; SESSION is "
                             "a folder name under output/ or a path (default: most recent)")
    parser.add_argument("--all", action="store_true",
                        help=f"with --forget: every session under {DEFAULT_ROOT}")
    parser.add_argument("inputs", nargs="*", help="person image(s) then the request")
    args = parser.parse_args()
    forgetting = args.forget is not None
    if args.all:
        if args.forget != "" or args.out or args.inputs:
            parser.error("--all only goes with a bare --forget")
        sessions = sorted(record.parent for record in DEFAULT_ROOT.glob(f"*/{SESSION_FILE}"))
        if not sessions:
            parser.error(f"no session under {DEFAULT_ROOT}")
        for out in sessions:
            session_ids(out)  # one bad record stops the run before anything is deleted
        results = [forget(out) for out in sessions]
        sys.exit(0 if all(results) else 1)
    if args.forget and args.out:
        parser.error("name the session either with --forget SESSION or with --out, not both")
    if args.forget:
        named = Path(args.forget).expanduser()
        out = (named if named.is_dir() else DEFAULT_ROOT / args.forget).resolve()
    elif args.out:
        out = args.out.expanduser().resolve()
    elif args.inputs and not forgetting:
        out = DEFAULT_ROOT / time.strftime("%Y%m%d-%H%M%S")
    else:
        # most recently used: continuing a session touches its record
        records = DEFAULT_ROOT.glob(f"*/{SESSION_FILE}")
        latest = max(records, key=lambda path: path.stat().st_mtime, default=None)
        if not latest:
            parser.error(f"no session under {DEFAULT_ROOT}; start one with IMAGE ... REQUEST")
        out = latest.parent
    record = out / SESSION_FILE

    ids = session_ids(out)
    if forgetting:
        if not ids:
            parser.error(f"no session recorded in {out}")
        sys.exit(0 if forget(out) else 1)

    if ids:
        if args.inputs:
            parser.error(f"{out} already has a session: run with only --out to continue it, "
                         "or --forget it first")
        record.touch()
        print(f"continuing session in {out}", file=sys.stderr)
        last = next((thread_id for thread_id in reversed(ids) if kept(thread_id)), ids[-1])
        code = launch(out, "resume", last)
    else:
        if len(args.inputs) < 2:
            parser.error("a new session needs IMAGE ... REQUEST")
        *images, request = args.inputs
        images = [Path(image) for image in images]
        for image in images:
            if not image.is_file():
                parser.error(f"not a file: {image}")
        out.mkdir(parents=True, exist_ok=True)
        copies = [out / f"input-{n}{image.suffix.lower()}" for n, image in enumerate(images, 1)]
        for image, copy in zip(images, copies):
            shutil.copy2(image, copy)
        image_args = [arg for copy in copies for arg in ("-i", str(copy))]
        code = launch(out, *image_args, "--", request)
    if not session_ids(out):
        sys.exit(f"Codex closed without a recorded session; the photo copies are in {out}\n"
                 'If it asked to review hooks, pick "Trust all and continue": '
                 "the hooks record the session and save its images.")
    for path in collect(out, closed=True):
        print(f"saved {path}")
    resume = sys.argv[0] if out.parent == DEFAULT_ROOT else f"{sys.argv[0]} --out {shlex.quote(str(out))}"
    print(f"\nsession paused, images in {out}\ncontinue with: {resume}\n"
          "(plain `codex resume` would not save images there)", file=sys.stderr)
    sys.exit(code)


if __name__ == "__main__":
    hook() if sys.argv[1:] == ["--hook"] else main()
