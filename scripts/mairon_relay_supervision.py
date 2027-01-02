"""Process ownership and read-only readiness for the supervised Messages relay."""

import errno
import fcntl
import os
import sqlite3
import stat
from contextlib import closing, contextmanager


class RelayAlreadyOwned(Exception):
    """Another relay owns this state directory."""


@contextmanager
def own_relay(state):
    # Do not unlink this inode: another worker may already hold its open handle.
    # Use a separate lock so decision/turn locks and the existing ledger stay intact.
    directory = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        ds = os.fstat(directory)
        if ds.st_uid != os.getuid() or stat.S_IMODE(ds.st_mode) & 0o077:
            raise PermissionError("relay state must be private and owner-controlled")
        fd = os.open(".relay-owner.lock", os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o600, dir_fd=directory)
        try:
            fs = os.fstat(fd)
            if (not stat.S_ISREG(fs.st_mode) or fs.st_uid != os.getuid()
                    or fs.st_nlink != 1 or stat.S_IMODE(fs.st_mode) & 0o077):
                raise PermissionError("relay owner lock is unsafe")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RelayAlreadyOwned from exc
            yield
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def messages_readiness(database, peer):
    """Probe only the configured one-to-one destination. Never read the relay ledger."""
    if not peer:
        return "destination_not_configured"
    # SQLite's CANTOPEN is ambiguous. Check the actual protected files first,
    # including the live WAL/SHM when present, without following symlinks.
    for filename, optional in ((database, False), (database.with_name(database.name + "-wal"), True),
                               (database.with_name(database.name + "-shm"), True)):
        try:
            fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    return "messages_unavailable"
            finally:
                os.close(fd)
        except FileNotFoundError:
            if not optional:
                return "messages_store_missing"
        except OSError as exc:
            if exc.errno in (errno.EPERM, errno.EACCES):
                return "messages_access_denied"
            return "messages_unavailable"
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            count = db.execute(
                "SELECT 1 FROM chat WHERE chat_identifier=? AND service_name='iMessage' AND style=45 LIMIT 2",
                (peer,),
            ).fetchall()
    except sqlite3.Error:
        return "messages_unavailable"
    return "ready" if len(count) == 1 else "destination_unavailable"


def read_relay_private(path):
    # 8 KiB is ample for the existing bearer and peer. Do not follow a symlink,
    # block on a pipe, or read content from an unowned/shared file.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        fs = os.fstat(fd)
        if (not stat.S_ISREG(fs.st_mode) or fs.st_uid != os.getuid()
                or fs.st_nlink != 1 or stat.S_IMODE(fs.st_mode) & 0o077 or fs.st_size > 8192):
            raise PermissionError("relay configuration is not an owner-only file")
        return os.read(fd, 8193).decode().strip()
    finally:
        os.close(fd)
