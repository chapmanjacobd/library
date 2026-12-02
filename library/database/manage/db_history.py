import sqlite3

from library.utils import consts, db_utils, iterables
from library.utils.log_utils import log


def create(args):
    args.db.execute(
        """
        CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            media_id INTEGER NOT NULL,
            time_played INTEGER DEFAULT (strftime('%s', 'now')),
            playhead INTEGER,
            done INTEGER
        ) STRICT;
        """
    )
    args.db.execute("CREATE INDEX IF NOT EXISTS history_media_idx ON history (media_id);")


def exists(args, media_id) -> bool:
    try:
        known = args.db.execute(
            "select 1 from history where media_id=?",
            [media_id],
        ).fetchone()
    except sqlite3.OperationalError as excinfo:
        log.debug(excinfo)
        return False
    if known is None:
        return False
    return True


def add(args, paths=None, media_ids=None, time_played=None, playhead=None, mark_done=None):
    if getattr(args, "simulate", False):
        return 0

    media_ids = media_ids or []
    if paths:
        for path in paths:
            media_ids.extend([d["id"] for d in args.db.query("select id from media where path = ?", [path])])
    if not media_ids:
        return 0

    rows = [
        {
            "media_id": media_id,
            "time_played": time_played or consts.now(),
            "playhead": playhead or 0,
            "done": mark_done,
        }
        for media_id in media_ids
        if media_id
    ]
    if not rows:
        return 0

    with db_utils.write_transaction(args.db):
        args.db["history"].insert_all(iterables.list_dict_filter_bool(rows), alter=True)
    return len(media_ids)


def remove(args, paths=None, media_ids=None):
    if getattr(args, "simulate", False):
        return

    media_ids = media_ids or []
    if paths:
        for path in paths:
            media_ids.extend([d["id"] for d in args.db.query("select id from media where path = ?", [path])])

    with args.db.conn:
        for media_id in media_ids:
            args.db.conn.execute("DELETE from history WHERE media_id = ?", [media_id])
