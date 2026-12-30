"""Historial de versiones: que hay guardado en _historial, limpieza y restauracion.

En disco: <copia>/_historial/<fecha>/<origen>/<ruta>. El indice SQLite solo acelera las
busquedas; si se pierde se reconstruye leyendo las carpetas.
"""

import os
import shutil
import sqlite3
from datetime import datetime, timedelta

from constants import HISTORY_DB, HISTORY_SUBDIR, STAMP_FORMAT
from winutil import long_path, remove_tree


def parse_stamp(name):
    try:
        return datetime.strptime(name, STAMP_FORMAT)
    except ValueError:
        return None


class HistoryStore:
    def __init__(self, backup_root, db_path=None):
        self.root = os.path.join(backup_root, HISTORY_SUBDIR)
        db_path = db_path or HISTORY_DB
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db = sqlite3.connect(db_path, timeout=30)
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS versions(
                root TEXT, stamp TEXT, source TEXT, rel TEXT, size INTEGER, mtime REAL,
                reason TEXT, PRIMARY KEY(root, stamp, source, rel)) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS by_file ON versions(root, source, rel, stamp);
            CREATE TABLE IF NOT EXISTS snapshots(root TEXT, stamp TEXT, PRIMARY KEY(root, stamp));
            """
        )
        self.key = self.root.lower()

    def close(self):
        self.db.close()

    def stamps(self):
        """Fechas guardadas en disco, la mas reciente primero."""
        try:
            with os.scandir(long_path(self.root)) as it:
                names = [e.name for e in it if e.is_dir() and parse_stamp(e.name)]
        except FileNotFoundError:
            return []
        return sorted(names, reverse=True)

    def sync_index(self):
        """Cuadra el indice con lo que hay de verdad en el disco."""
        on_disk = set(self.stamps())
        known = {r[0] for r in self.db.execute(
            "SELECT stamp FROM snapshots WHERE root=?", (self.key,))}
        with self.db:
            for stamp in known - on_disk:
                self._forget(stamp)
            for stamp in on_disk - known:
                self._index_snapshot(stamp)

    def _index_snapshot(self, stamp):
        base = long_path(os.path.join(self.root, stamp))
        rows = []
        for folder, _dirs, files in os.walk(base):
            for name in files:
                full = os.path.join(folder, name)
                source, _, rel = os.path.relpath(full, base).partition("\\")
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                rows.append((self.key, stamp, source, rel, st.st_size, st.st_mtime, "borrado"))
        self.db.executemany("INSERT OR REPLACE INTO versions VALUES(?,?,?,?,?,?,?)", rows)
        self._mark(stamp)

    def _mark(self, stamp):
        self.db.execute("INSERT OR IGNORE INTO snapshots VALUES(?,?)", (self.key, stamp))

    def _forget(self, stamp):
        self.db.execute("DELETE FROM versions WHERE root=? AND stamp=?", (self.key, stamp))
        self.db.execute("DELETE FROM snapshots WHERE root=? AND stamp=?", (self.key, stamp))

    def path_of(self, stamp, source, rel):
        return os.path.join(self.root, stamp, source, rel) if rel else \
            os.path.join(self.root, stamp, source)

    def last_version(self, source, rel):
        """Fecha de la ultima version guardada de un archivo, o None."""
        row = self.db.execute(
            "SELECT MAX(stamp) FROM versions WHERE root=? AND source=? AND rel=?",
            (self.key, source, rel)).fetchone()
        return parse_stamp(row[0]) if row and row[0] else None

    def archive(self, current, stamp, source, rel, reason):
        """Mueve un archivo de la copia al historial."""
        target = long_path(self.path_of(stamp, source, rel))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        st = os.stat(current)
        os.replace(current, target)
        self.db.execute("INSERT OR REPLACE INTO versions VALUES(?,?,?,?,?,?,?)",
                        (self.key, stamp, source, rel, st.st_size, st.st_mtime, reason))
        self._mark(stamp)
        return target

    def undo_archive(self, target, current, stamp, source, rel):
        os.replace(target, current)
        self.db.execute("DELETE FROM versions WHERE root=? AND stamp=? AND source=? AND rel=?",
                        (self.key, stamp, source, rel))

    def commit(self):
        self.db.commit()

    def total_size(self):
        return self.db.execute("SELECT COALESCE(SUM(size),0) FROM versions WHERE root=?",
                               (self.key,)).fetchone()[0]

    def prune(self, days, max_bytes, now=None):
        """Borra lo que pase de 'days' dias y, si aun ocupa demasiado, lo mas viejo.

        Retorna (borrados, errores), donde errores es una lista de textos.
        """
        limit = (now or datetime.now()) - timedelta(days=days)
        removed, errors = [], []
        total = self.total_size()
        stamps = self.stamps()
        for stamp in reversed(stamps):  # del mas viejo al mas nuevo
            expired = parse_stamp(stamp) < limit
            if not expired and (total <= max_bytes or stamp == stamps[0]):
                break
            size = self.db.execute(
                "SELECT COALESCE(SUM(size),0) FROM versions WHERE root=? AND stamp=?",
                (self.key, stamp)).fetchone()[0]
            try:
                remove_tree(os.path.join(self.root, stamp))
            except OSError as e:
                errors.append(f"No se pudo borrar el historial {stamp}: {e}")
                continue
            self._forget(stamp)
            total -= size
            removed.append(stamp)
        self.db.commit()
        return removed, errors

    def search(self, text, limit=300):
        """Archivos con versiones cuyo nombre o ruta contiene el texto."""
        like = "%" + text.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        return self.db.execute(
            """SELECT source, rel, COUNT(*), MAX(stamp) FROM versions
               WHERE root=? AND (rel LIKE ? ESCAPE '!' OR source LIKE ? ESCAPE '!')
               GROUP BY source, rel ORDER BY MAX(stamp) DESC LIMIT ?""",
            (self.key, like, like, limit)).fetchall()

    def versions(self, source, rel):
        return self.db.execute(
            """SELECT stamp, size, mtime, reason FROM versions
               WHERE root=? AND source=? AND rel=? ORDER BY stamp DESC""",
            (self.key, source, rel)).fetchall()


def restore_file(saved, target):
    """Recupera un archivo. Si ya hay uno en ese sitio lo conserva con otro nombre.

    Retorna la ruta donde ha quedado el archivo que habia, o None.
    """
    os.makedirs(long_path(os.path.dirname(target)), exist_ok=True)
    tmp = target + ".restaurando"
    shutil.copy2(long_path(saved), long_path(tmp))
    kept = None
    if os.path.lexists(long_path(target)):
        stem, ext = os.path.splitext(target)
        kept, n = f"{stem} (antes de restaurar){ext}", 2
        while os.path.lexists(long_path(kept)):
            kept, n = f"{stem} (antes de restaurar {n}){ext}", n + 1
        os.rename(long_path(target), long_path(kept))
    os.rename(long_path(tmp), long_path(target))
    return kept
