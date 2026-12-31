"""Run old entries through brigit again on a throwaway copy, to test a change to how it
works (journal.replay). Nothing real is changed. Run it where the entries are:

    uv run python manage.py replay -o replay.md             # the test set, one brigit
    uv run python manage.py replay 114 129 -o replay.md     # only these entries
    uv run python manage.py replay --both -o replay.md      # and with splitting, too
    uv run python manage.py replay 100 134 --talk -o replay.md
                              # everything typed from 100 to 134, in order, as one conversation

If the entries are on a server that runs an older Dagda, copy them out there, move the file
here (it holds everything logged, so keep it private and delete it after), then use --data:

    manage.py dumpdata -e contenttypes -e auth.permission -e sessions -e admin.logentry \
        -o entries.json
    uv run python manage.py replay --data entries.json -o replay.md

It takes about as long as brigit took the first time (a few minutes an entry), and new
entries wait their turn for brigit meanwhile. The file is written as it goes, so stopping
part way keeps what is done.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.test import override_settings

from agent.llm import get_client
from dagda import __version__
from journal import replay
from journal.models import Entry

LEFT_OUT = ("contenttypes", "auth.permission", "sessions", "admin.logentry")


def _restore(clean: Path, base: Path) -> None:
    """Put the copy back as it was, without what SQLite still had waiting beside it."""
    connection.close()
    for extra in ("-wal", "-shm"):
        Path(f"{base}{extra}").unlink(missing_ok=True)
    shutil.copyfile(clean, base)


def _code_version() -> str:
    """Which code this was, so a result from an old checkout can't pass for a new one."""
    git = ["git", "-C", str(settings.BASE_DIR), "log", "-1", "--format=%h, %s (%ad)"]
    try:
        commit = subprocess.run(git, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        commit = "commit unknown"
    return f"Dagda {__version__}, {commit}"


def _entries_in(data: Path) -> set[int]:
    try:
        rows = json.loads(data.read_text(encoding="utf-8"))
        return {row["pk"] for row in rows if row["model"] == "journal.entry"}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise CommandError(f"Can't read {data} as a dumpdata file: {exc}") from exc


class Command(BaseCommand):
    help = "Run old entries through brigit again on a throwaway copy of the database."

    def add_arguments(self, parser):
        parser.add_argument("entries", nargs="*", type=int, help="Entry numbers (default: all 39)")
        parser.add_argument("--both", action="store_true", help="Run them split up as well.")
        parser.add_argument(
            "--talk",
            action="store_true",
            help="Run everything typed from the first number to the last as one conversation.",
        )
        parser.add_argument("-o", "--output", default="replay.md", help="File to write.")
        parser.add_argument("--data", help="Read the entries from a dumpdata file instead.")
        parser.add_argument("--on-copy", help="Used by the command itself.")

    def handle(self, *args, entries, both, talk, output, data, on_copy, **options):
        if talk and (len(entries) != 2 or both):
            raise CommandError("--talk takes the first and last entry number, without --both.")
        if on_copy:
            self._run(Path(on_copy), entries, both, Path(output), talk)
            return
        wanted = entries or list(replay.TEST_SET)
        if data:
            found = _entries_in(Path(data)) & set(wanted)
        else:
            found = set(Entry.objects.filter(pk__in=wanted).values_list("pk", flat=True))
        place = "that file" if data else "this database"
        if not found:
            raise CommandError(f"None of those entries are in {place}.")
        if missing := [n for n in wanted if n not in found]:
            self.stdout.write(f"Not in {place}, skipped: {', '.join(map(str, missing))}")
        if why := replay.check_brigit(get_client()):
            raise CommandError(f"brigit didn't answer: {why}")
        self.stdout.write(_code_version())
        # a private folder, deleted at the end: it holds a copy of everything logged
        with tempfile.TemporaryDirectory(prefix="dagda-replay-") as tmp:
            dump, copy = Path(tmp) / "dump.json", Path(tmp) / "base.sqlite3"
            self.stdout.write("Copying the database...")
            if data:
                shutil.copyfile(data, dump)
            else:
                call_command("dumpdata", exclude=LEFT_OUT, output=str(dump), verbosity=0)
            env = {**os.environ, "DAGDA_DATABASE_URL": "", "DAGDA_DB_PATH": str(copy)}
            manage = [sys.executable, str(settings.BASE_DIR / "manage.py")]
            for step in (
                ["migrate", "--noinput"],
                ["createcachetable"],
                ["flush", "--noinput"],  # rows the migrations made; the copy brings its own
                ["loaddata", str(dump)],
            ):
                subprocess.run([*manage, *step, "-v", "0"], env=env, check=True)
            dump.unlink()
            command = ["replay", *(str(n) for n in wanted if n in found)]
            command += ["--on-copy", str(copy), "-o", str(Path(output).resolve())]
            flags = [*(["--both"] if both else []), *(["--talk"] if talk else [])]
            subprocess.run([*manage, *command, *flags], env=env, check=True)

    def _one(self, pk: int, client) -> replay.Outcome:
        """One entry's run. A crash is written down, so it can't end an overnight run."""
        try:
            return replay.run(Entry.objects.get(pk=pk), client)
        except Exception as exc:
            self.stderr.write(traceback.format_exc())
            return replay.Outcome(status="the test itself crashed", result=f"{exc}")

    def _run(self, base: Path, entries, both: bool, output: Path, talk: bool) -> None:
        # Two runs at once share brigit, which makes both slow, and mix their results.
        with Path(tempfile.gettempdir(), "dagda-replay.lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise CommandError("Another replay is still running on this machine.") from exc
            self._replay(base, entries, both, output, talk)

    def _talk(self, entries: list[int], output: Path) -> None:
        output.write_text(
            f"# brigit, run again as one conversation\n\n{_code_version()}, "
            f"LLM_CONTEXT_TOKENS {settings.LLM_CONTEXT_TOKENS}\n\n",
            encoding="utf-8",
        )

        def write(text: str) -> None:
            with output.open("a", encoding="utf-8") as file:
                file.write(text + "\n")

        # the real calendar and phone must never hear about any of this
        with override_settings(LLM_CONVERSATION=True, CALDAV_URL="", NTFY_URL="", NTFY_TOPIC=""):
            found = replay.typed_between(*entries)
            write(replay.totals(replay.talk(found, get_client(), write, self.stdout.write)))
        self.stdout.write(f"Wrote {output}")

    def _replay(self, base: Path, entries, both: bool, output: Path, talk: bool) -> None:
        db = settings.DATABASES["default"]
        if "sqlite" not in db["ENGINE"] or Path(db["NAME"]) != base:
            raise CommandError("Not on the copy: run the command without --on-copy.")
        if talk:
            self._talk(entries, output)
            return
        with connection.cursor() as cursor:  # everything into the one file
            cursor.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        clean = base.with_name("clean.sqlite3")
        connection.close()
        shutil.copyfile(base, clean)
        versions = [("One brigit", True), *([("Split up", False)] if both else [])]
        client, rows = get_client(), []
        output.write_text(f"# brigit, run again\n\n{_code_version()}\n\n", encoding="utf-8")
        for n, pk in enumerate(entries, 1):
            entry = Entry.objects.get(pk=pk)
            results = [("At the time", replay.outcome(entry))]
            for name, on in versions:
                self.stdout.write(f"{n} of {len(entries)}: entry {pk}, {name.lower()}...")
                # the real calendar and phone must never hear about any of this
                with override_settings(
                    LLM_WHOLE_MESSAGE=on, CALDAV_URL="", NTFY_URL="", NTFY_TOPIC=""
                ):
                    results.append((name, self._one(pk, client)))
                _restore(clean, base)
            rows.append(results)
            with output.open("a", encoding="utf-8") as file:
                file.write(replay.entry_lines(entry, results) + "\n")
        with output.open("a", encoding="utf-8") as file:
            file.write(replay.totals(rows))
        self.stdout.write(f"Wrote {output}")
