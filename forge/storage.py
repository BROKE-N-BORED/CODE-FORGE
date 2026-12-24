"""SQLite-backed conversation history.

Forge v2 (F6): conversations now remember WHICH MODEL and WHICH PROJECT
they belong to. The v1 bug — old threads silently continuing under
whatever model the dropdown happened to sit on — is fixed by storing
both and restoring/warning on load.
"""
import json, os, shutil, sqlite3
from pathlib import Path

from . import fileperms, scrub as scrub_mod


class CorruptConversationError(ValueError):
    """Sweep R140: one conversation's stored messages cannot be
    parsed. Raised (as a ValueError, like the JSONDecodeError it
    replaces) so the failure names the damaged conversation instead
    of surfacing as a bare decode error from deep inside load /
    export_text / fork."""


def _parse_messages(raw, conversation_id):
    try:
        data = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise CorruptConversationError(
            f"Conversation {conversation_id} is damaged — its stored "
            f"messages can't be read ({exc}). The rest of the history "
            "is unaffected.") from exc
    if not isinstance(data, list):
        raise CorruptConversationError(
            f"Conversation {conversation_id} is damaged — its stored "
            "messages are not a message list.")
    return data


class ConversationStore:
    def __init__(self, path: Path):
        self.path = path
        existed = self.path.exists()
        try:
            self._init_schema()
        except sqlite3.DatabaseError:
            # Audit P0-2: a corrupt database file used to brick
            # startup. sqlite3.connect is lazy, so the first
            # statement raised here, uncaught, and the app exited
            # before any window opened. Mirror the settings-file
            # quarantine (Sweep R40): move the unreadable file aside
            # to <name>.corrupt, best-effort, and start fresh. The
            # owner's history stays readable in the .corrupt file
            # for a future repair instead of being overwritten. A
            # path that did not exist cannot be corrupt: re-raise.
            if not existed:
                raise
            try:
                self.path.replace(
                    self.path.with_name(self.path.name + ".corrupt"))
            except OSError:
                pass
            self._init_schema()
        # S2: the database holds whole conversations — private file.
        fileperms.ensure_private_file(self.path)

    def _init_schema(self):
        # The connection is closed explicitly in the finally: used
        # as a context manager it commits or rolls back on exit but
        # stays open, and an open handle can block the quarantine
        # rename on some platforms.
        db = self._connect()
        try:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS conversations (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, messages TEXT NOT NULL)")
                cols = {r[1] for r in db.execute("PRAGMA table_info(conversations)")}
                if "model" not in cols:
                    db.execute("ALTER TABLE conversations ADD COLUMN model TEXT")
                if "project" not in cols:
                    db.execute("ALTER TABLE conversations ADD COLUMN project TEXT")
        finally:
            db.close()

    def _connect(self):
        # Sweep R149 (locking half): overlapping writers (the main
        # window plus deck-triggered saves) used to surface raw
        # "database is locked" errors — a busy timeout lets a writer
        # wait for the other's transaction instead.
        db = sqlite3.connect(self.path, timeout=5.0)
        db.execute("PRAGMA busy_timeout = 5000")
        db.row_factory = sqlite3.Row
        return db

    def save(self, conversation_id, messages, model=None, project=None):
        visible = [m for m in messages if m.get("role") in ("user", "assistant", "system", "tool")]
        # Image payloads are intentionally excluded from persistent history to keep the database small.
        # S2 central scrub (audit S1-16): message text is scrubbed
        # BEFORE it persists, so a secret in a prompt or tool result
        # does not live in the database (and therefore not in any
        # export, which reads the database — title included).  Fail-soft
        # inside the scrubber; ordinary text is stored byte-identical.
        clean = scrub_mod.scrub_obj(
            [{k: v for k, v in m.items() if k != "images"} for m in visible])
        # The title is the first line of the first user message with
        # real text. Blank / None / non-string contents are skipped —
        # the old one-liner indexed splitlines()[0] on whatever came
        # first and crashed the save on an empty first message.
        title = "New conversation"
        for m in clean:
            if m.get("role") != "user":
                continue
            content = m.get("content")
            if isinstance(content, str) and content.strip():
                title = content.strip().splitlines()[0][:64]
                break
        with self._connect() as db:
            if conversation_id is None:
                cur = db.execute("INSERT INTO conversations(title,messages,model,project) VALUES(?,?,?,?)",
                                 (title, json.dumps(clean), model, project))
                new_id = cur.lastrowid
                fileperms.ensure_private_file(self.path)
                return new_id
            cur = db.execute("UPDATE conversations SET title=?, updated_at=CURRENT_TIMESTAMP, messages=?, model=?, project=? WHERE id=?",
                       (title, json.dumps(clean), model, project, conversation_id))
            if cur.rowcount == 0:
                # Sweep R148: the UPDATE path used to report success
                # while writing nothing when the id had been deleted
                # in another window — the turn was silently lost.
                # The caller still holds this id, so the row is
                # recreated under it.
                db.execute("INSERT INTO conversations(id,title,messages,model,project) VALUES(?,?,?,?,?)",
                           (conversation_id, title, json.dumps(clean), model, project))
            fileperms.ensure_private_file(self.path)
            return conversation_id

    def recent(self, limit=30):
        with self._connect() as db:
            return [dict(r) for r in db.execute("SELECT id,title,updated_at,model,project FROM conversations ORDER BY updated_at DESC,id DESC LIMIT ?", (limit,))]

    def delete(self, conversation_id):
        """Remove a conversation for good. True iff a row went away."""
        with self._connect() as db:
            cur = db.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
            return cur.rowcount > 0

    def search(self, query, limit=200):
        """Conversations whose title or message text contains `query`
        (case-insensitive), newest first — the same row shape as
        recent(). A blank query is just recent(). The query is matched
        literally: LIKE's %/_ wildcards are escaped away."""
        query = (query or "").strip()
        if not query:
            return self.recent(limit)
        like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with self._connect() as db:
            return [dict(r) for r in db.execute(
                "SELECT id,title,updated_at,model,project FROM conversations "
                "WHERE LOWER(title) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(messages) LIKE LOWER(?) ESCAPE '\\' "
                "ORDER BY updated_at DESC,id DESC LIMIT ?", (like, like, limit))]

    def export_text(self, conversation_id):
        """A Markdown transcript of a stored conversation, or None
        when the id is unknown."""
        headings = {"user": "You", "assistant": "Forge",
                    "system": "System", "tool": "Tool"}
        with self._connect() as db:
            row = db.execute("SELECT title,messages,model,project FROM conversations WHERE id=?",
                             (conversation_id,)).fetchone()
        if not row:
            return None
        lines = [f"# {row['title'] or 'Conversation'}"]
        facts = []
        if row["model"]:
            facts.append(f"Model: {row['model']}")
        if row["project"]:
            facts.append(f"Project: {row['project']}")
        if facts:
            lines += ["", " · ".join(facts)]
        for m in _parse_messages(row["messages"], conversation_id):
            role = str(m.get("role") or "")
            content = m.get("content")
            body = content if isinstance(content, str) else json.dumps(content)
            lines += ["", f"## {headings.get(role, role.title() or 'Message')}", "", body]
        lines.append("")
        return "\n".join(lines)

    def load(self, conversation_id):
        with self._connect() as db:
            row = db.execute("SELECT messages FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        return _parse_messages(row["messages"], conversation_id) if row else None

    def fork(self, conversation_id, upto_index):
        """Copy a conversation up to and including message `upto_index`
        into a NEW conversation (the original is untouched) so the owner
        can try a second approach from that point. Returns the new id."""
        with self._connect() as db:
            row = db.execute("SELECT title,messages,model,project FROM conversations WHERE id=?",
                             (conversation_id,)).fetchone()
            if not row:
                return None
            messages = _parse_messages(row["messages"], conversation_id)[: upto_index + 1]
            cur = db.execute("INSERT INTO conversations(title,messages,model,project) VALUES(?,?,?,?)",
                             ((row["title"] or "Conversation") + " (fork)",
                              json.dumps(messages), row["model"], row["project"]))
            return cur.lastrowid

    def meta(self, conversation_id):
        """(model, project) recorded for a conversation, or (None, None)."""
        with self._connect() as db:
            row = db.execute("SELECT model, project FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        return (row["model"], row["project"]) if row else (None, None)


#: Suffix for the pre-scrub backups (combined-list C14). The
#: backups hold the ORIGINAL, unscrubbed text — the completion
#: message says so and tells the owner to delete them after
#: verifying, because a backup of a secret is still a secret.
_PRE_SCRUB_SUFFIX = ".pre-scrub"


def _backup_private(path: Path) -> Path:
    """Copy `path` to `<path>.pre-scrub`, mode 0600. The backup
    is a byte copy of the original — unscrubbed by design."""
    backup = Path(str(path) + _PRE_SCRUB_SUFFIX)
    shutil.copy2(path, backup)
    fileperms.chmod_private(backup)
    return backup


def _new_redactions(before: str, after: str) -> int:
    """How many [redacted] markers the scrub ADDED (markers
    already present in the original are not counted twice)."""
    return max(0, after.count(scrub_mod.REDACTED)
               - before.count(scrub_mod.REDACTED))


def scrub_history(db_path, log_dir, app_dir=None):
    """One-time scrub of pre-S2 history (combined-list C14, S2
    T2): re-run the central scrub over every row of
    conversations.sqlite3 and every line of the forge-*.jsonl
    event logs, in place.

    Returns {"redactions": int, "conversations": int,
    "log_lines": int, "files_changed": [str], "files_backed_up":
    [str], "errors": [str]} — counts and file NAMES only, never
    values. A file is backed up (0600, same dir, ".pre-scrub"
    suffix) and rewritten ONLY when the scrub changes it; a file
    the scrub leaves byte-identical is untouched, with no backup.
    The DB rewrite is one transaction: any failure rolls it back,
    so the database is never left half-scrubbed. One bad file
    never blocks the rest — its error is recorded by name and
    the scrub carries on."""
    result = {"redactions": 0, "conversations": 0, "log_lines": 0,
              "files_changed": [], "files_backed_up": [], "errors": []}
    db_path = Path(db_path)
    if db_path.exists():
        try:
            db = sqlite3.connect(db_path, timeout=5.0)
            db.row_factory = sqlite3.Row
            try:
                rows = db.execute(
                    "SELECT id, title, messages FROM conversations"
                    ).fetchall()
            except sqlite3.Error as exc:
                result["errors"].append(
                    "conversations.sqlite3 could not be read "
                    f"({exc})")
                rows = None
            if rows is not None:
                updates = []
                for row in rows:
                    old_title = row["title"] or ""
                    old_messages = row["messages"] or ""
                    new_title = scrub_mod.scrub_text(
                        old_title, app_dir=app_dir)
                    try:
                        parsed = json.loads(old_messages)
                        clean = scrub_mod.scrub_obj(
                            parsed, app_dir=app_dir)
                        # Re-dump only when the scrub changed a
                        # VALUE — a blind re-dump would rewrite
                        # every row on formatting alone.
                        new_messages = (json.dumps(clean)
                                        if clean != parsed
                                        else old_messages)
                    except (ValueError, TypeError):
                        # An unparseable row is still a secret
                        # carrier — scrub the raw text instead of
                        # skipping it.
                        new_messages = scrub_mod.scrub_text(
                            old_messages, app_dir=app_dir)
                    if (new_title == old_title
                            and new_messages == old_messages):
                        continue
                    count = (_new_redactions(old_title, new_title)
                             + _new_redactions(old_messages,
                                               new_messages))
                    updates.append((new_title, new_messages,
                                    row["id"], count))
                if updates:
                    backup = _backup_private(db_path)
                    result["files_backed_up"].append(str(backup))
                    try:
                        with db:
                            for new_title, new_messages, row_id, _n \
                                    in updates:
                                db.execute(
                                    "UPDATE conversations SET title=?, "
                                    "messages=? WHERE id=?",
                                    (new_title, new_messages, row_id))
                    except sqlite3.Error as exc:
                        # The context manager rolled the whole
                        # rewrite back — the database is intact.
                        result["errors"].append(
                            "conversations.sqlite3 could not be "
                            f"rewritten ({exc}) — no rows were changed")
                        updates = []
                    if updates:
                        result["redactions"] += sum(u[3] for u in updates)
                        result["conversations"] += len(updates)
                        result["files_changed"].append(str(db_path))
            db.close()
        except Exception as exc:
            result["errors"].append(
                f"conversations.sqlite3 could not be scrubbed ({exc})")
    log_dir = Path(log_dir)
    if log_dir.is_dir():
        for path in sorted(log_dir.glob("forge-*.jsonl")):
            try:
                raw = path.read_bytes()
            except OSError as exc:
                result["errors"].append(
                    f"{path.name} could not be read ({exc})")
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                # surrogateescape round-trips undecodable bytes, so
                # a rewrite never corrupts a line it did not touch.
                text = raw.decode("utf-8", errors="surrogateescape")
            lines = text.splitlines(keepends=True)
            out = []
            changed_lines = 0
            redactions = 0
            for line in lines:
                clean = scrub_mod.scrub_text(line, app_dir=app_dir)
                if clean != line:
                    changed_lines += 1
                    redactions += _new_redactions(line, clean)
                out.append(clean)
            if not changed_lines:
                continue
            try:
                backup = _backup_private(path)
            except OSError as exc:
                result["errors"].append(
                    f"{path.name} could not be backed up ({exc})")
                continue
            result["files_backed_up"].append(str(backup))
            tmp = path.with_suffix(".jsonl.tmp")
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                             0o600)
                try:
                    os.write(fd, "".join(out).encode(
                        "utf-8", errors="surrogateescape"))
                finally:
                    os.close(fd)
                if os.name == "posix":
                    os.chmod(tmp, 0o600)
                tmp.replace(path)
            except OSError as exc:
                result["errors"].append(
                    f"{path.name} could not be rewritten ({exc})")
                try:
                    tmp.unlink()
                except OSError:
                    pass
                continue
            result["redactions"] += redactions
            result["log_lines"] += changed_lines
            result["files_changed"].append(str(path))
    return result
