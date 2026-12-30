"""Motor de backup silencioso. Lo lanzan el vigilante y la aplicacion.

Primero compara origen y copia, y despues aplica los cambios archivo a archivo. Nada de la
copia se sustituye ni se borra sin pasar antes por el historial.
"""

import argparse
import fnmatch
import json
import os
import shutil
import sys
import time
from datetime import datetime, timedelta

from backup_config import BackupConfig
from constants import (
    EXIT_BUSY, EXIT_ERROR, EXIT_NO_DRIVE, EXIT_OK, EXIT_WARNINGS, HISTORY_SUBDIR,
    LAST_BACKUP_FILE, PROGRESS_FILE, RUNS_FILE, STAMP_FORMAT, STATUS_FILE,
)
from drive_detector import find_target_drive
from history import HistoryStore, parse_stamp
from logger_setup import setup_logger
from shutdown_blocker import ShutdownBlocker
from winutil import (
    SingleInstance, fmt_bytes, long_path, read_json, remove_file, remove_tree, write_json,
)

SYSTEM_DIRS = {"$recycle.bin", "system volume information", ".trash"}
TMP_SUFFIX = ".~btcopia"
PARTIAL_SUFFIX = ".parcial"
MTIME_TOLERANCE = 2.0            # FAT/exFAT redondean la fecha a 2 segundos
VERSION_GAP = timedelta(hours=1)  # como mucho una version por hora y archivo
EMPTY_GUARD = 20                 # archivos en la copia a partir de los que un vacio es raro
MIN_FREE = 200 * 1024 * 1024
MAX_PROBLEMS = 200

OK, WARN, ERROR = "ok", "avisos", "error"
_RANK = {OK: 0, WARN: 1, ERROR: 2}


class AbortBackup(Exception):
    """No tiene sentido seguir: disco desconectado o lleno."""


def _reason(exc):
    code = getattr(exc, "winerror", None)
    if code in (32, 33):
        return "lo esta usando otro programa"
    if code == 5:
        return "Windows deniega el acceso"
    if code in (362, 389, 395, 426):
        return "esta en la nube y no se pudo descargar"
    return getattr(exc, "strerror", None) or str(exc)


class SourceReport:
    def __init__(self, source):
        self.name, self.path = source["dest"], source["path"]
        self.files = self.new = self.changed = self.deleted = self.versions = 0
        self.bytes = self.size = 0
        self.problems, self.problem_count = [], 0
        self.notes = []
        self.failed = None
        self.scope = None  # carpetas miradas; None = todas

    def problem(self, rel, why):
        self.problem_count += 1
        if len(self.problems) < MAX_PROBLEMS:
            self.problems.append({"archivo": rel, "motivo": why})

    @property
    def result(self):
        return ERROR if self.failed else WARN if self.problem_count else OK

    def to_dict(self):
        data = {k: v for k, v in vars(self).items() if k != "scope"}
        data["result"] = self.result
        data["when"] = datetime.now().isoformat(timespec="seconds")
        return data

    def merged(self, old):
        """Como to_dict, pero si solo se miro una parte conserva lo que se sabia del resto."""
        data = self.to_dict()
        if self.scope is None or self.failed or not old:
            return data
        data["files"] = max(0, old["files"] + self.new - self.deleted)
        data["size"] = old["size"]
        data["notes"] = old["notes"] + [n for n in self.notes if n not in old["notes"]]
        if not old["failed"]:
            kept = [p for p in old["problems"] if not self._looked(p["archivo"])]
            unlisted = old["problem_count"] - len(old["problems"])
            data["problems"] = (self.problems + kept)[:MAX_PROBLEMS]
            data["problem_count"] = self.problem_count + len(kept) + unlisted
            data["result"] = WARN if data["problem_count"] else OK
        return data

    def _looked(self, rel):
        folder = os.path.dirname(rel)
        return folder in self.scope or any(
            deep and (not p or (rel + "\\").startswith(p + "\\")) for p, deep in self.scope.items())


class Plan:
    def __init__(self):
        self.mkdirs = []    # (ruta en copia, rel)
        self.copies = []    # (origen, copia, rel, tamano, existe, versionar)
        self.deletes = []   # (copia, rel)
        self.rmdirs = []    # carpetas de la copia que sobran, de fuera a dentro
        self.trash = []     # temporales de una copia interrumpida
        self.dest_files = 0

    @property
    def bytes(self):
        return sum(c[3] for c in self.copies)

    def empty(self):
        return not (self.mkdirs or self.copies or self.deletes or self.rmdirs or self.trash)


class BackupEngine:
    def __init__(self, config, logger, on_progress=None):
        self.config = config
        self.logger = logger
        self.now = datetime.now()
        self.stamp = self.now.strftime(STAMP_FORMAT)
        self.reports = []
        self.message = ""
        self.history = None
        self.changes = {}  # nombre de origen -> {carpeta: entera}; vacio = todo
        self._last_progress = 0
        self._on_progress = on_progress or (lambda data: write_json(PROGRESS_FILE, data))

    # ------------------------------------------------------------------ #
    # Entrada                                                              #
    # ------------------------------------------------------------------ #

    def run(self, only=None, changes=None):
        """Hace el backup. Retorna codigo EXIT_*.

        'only' limita a esos nombres de origen. 'changes' limita ademas algunos de ellos a las
        carpetas que han cambiado: {nombre: {carpeta: True si hay que mirarla entera}}.
        """
        self.changes = changes or {}
        lock = SingleInstance("motor")
        if not lock.acquire():
            self.logger.info("Ya hay otro backup en curso; este no hace falta.")
            return EXIT_BUSY
        started = time.monotonic()
        try:
            drive = find_target_drive(self.config)
            if not drive:
                self.logger.info("El disco de destino no esta conectado.")
                return EXIT_NO_DRIVE
            root = os.path.join(drive + "\\", self.config.backup_subfolder)
            result = self.run_to(root, only)
            self._save_result(root, result, time.monotonic() - started, only)
            return {OK: EXIT_OK, WARN: EXIT_WARNINGS, ERROR: EXIT_ERROR}[result]
        finally:
            try:
                remove_file(PROGRESS_FILE)
            except OSError:
                pass
            lock.release()

    def run_to(self, root, only=None):
        """Backup sobre una carpeta concreta. Retorna OK, WARN o ERROR."""
        sources = [s for s in self.config.sources if not only or s["dest"] in only]
        self.logger.info(f"=== Backup: {len(sources)} origen(es) -> {root} ===")
        try:
            os.makedirs(long_path(root), exist_ok=True)
            if self.config.backup_type == "full":
                self._run_full(root, sources)
            else:
                self._run_incremental(root, sources)
        except AbortBackup as e:
            self.message = str(e)
            self.logger.error(self.message)
        except Exception as e:
            self.message = f"Error inesperado: {e}"
            self.logger.error(self.message, exc_info=True)

        result = ERROR if self.message else max(
            (r.result for r in self.reports), key=_RANK.get, default=OK)
        self.logger.info(f"=== Backup terminado: {result} ===")
        return result

    def _run_incremental(self, root, sources):
        if self.config.history_enabled:
            self.history = HistoryStore(root)
            self.history.sync_index()
        try:
            for source in sources:
                self._backup_source(source, root)
            if self.history:
                self._prune_history()
        finally:
            if self.history:
                self.history.commit()
                self.history.close()
                self.history = None

    def _run_full(self, root, sources):
        """Copia completa en una carpeta con fecha. Hasta terminar lleva '.parcial'."""
        for name in os.listdir(root):
            if name.endswith(PARTIAL_SUFFIX) and parse_stamp(name[:-len(PARTIAL_SUFFIX)]):
                remove_tree(os.path.join(root, name))  # quedo a medias en otra ejecucion
        final = os.path.join(root, self.stamp)
        partial = final + PARTIAL_SUFFIX
        os.makedirs(partial)
        for source in sources:
            self._backup_source(source, partial)
        if all(r.failed for r in self.reports):
            remove_tree(partial)
            return
        os.rename(partial, final)
        done = sorted((n for n in os.listdir(root) if parse_stamp(n)), reverse=True)
        for name in done[max(1, self.config.max_backups):]:
            self.logger.info(f"Borrando copia completa antigua: {name}")
            try:
                remove_tree(os.path.join(root, name))
            except OSError as e:
                self.reports[-1].problem(name, f"copia antigua sin borrar: {_reason(e)}")

    def _prune_history(self):
        days = max(1, int(self.config.history_days))
        limit = max(1, float(self.config.history_max_gb)) * 1024 ** 3
        removed, errors = self.history.prune(days, limit, self.now)
        if removed:
            self.logger.info(f"Historial: borradas {len(removed)} fechas antiguas: {', '.join(removed)}")
        for text in errors:
            self.logger.error(text)
            if self.reports:
                self.reports[-1].problem(HISTORY_SUBDIR, text)

    # ------------------------------------------------------------------ #
    # Un origen                                                            #
    # ------------------------------------------------------------------ #

    def _backup_source(self, source, root):
        report = SourceReport(source)
        self.reports.append(report)
        src, dst = source["path"], os.path.join(root, source["dest"])
        self._progress(report.name, "Comparando", 0, 0, force=True)

        if not os.path.exists(long_path(src)):
            report.failed = "No se encuentra la carpeta. Su copia se conserva como estaba."
            self.logger.error(f"{src}: {report.failed}")
            return

        plan = Plan()
        if os.path.isfile(long_path(src)):
            self._plan_file(src, dst, plan, report)
        else:
            scope = self._scope(long_path(src), long_path(dst), self.changes.get(report.name))
            report.scope = scope
            for rel, deep in ({"": True} if scope is None else scope).items():
                in_db = any(os.path.exists(os.path.join(long_path(src), p, "ibdata1"))
                            for p in self._parents(rel))
                self._scan(os.path.join(long_path(src), rel) if rel else long_path(src),
                           os.path.join(long_path(dst), rel) if rel else long_path(dst),
                           rel, plan, report, in_db, (), deep)
            if scope is None and not report.files and not report.problem_count and plan.dest_files >= EMPTY_GUARD:
                report.failed = (f"La carpeta aparece vacia y su copia tiene {plan.dest_files} "
                                 "archivos. No se ha borrado nada.")
                self.logger.error(f"{src}: {report.failed}")
                return

        if not plan.empty():
            self._check_space(root, plan.bytes)
            self._apply(plan, report, dst)
        self.logger.info(
            f"{report.name}: {report.files} archivos, {report.new} nuevos, {report.changed} "
            f"modificados, {report.deleted} borrados, {report.versions} versiones guardadas, "
            f"{fmt_bytes(report.bytes)} copiados, {report.problem_count} avisos")
        for p in report.problems[:20]:
            self.logger.warning(f"  {p['archivo']}: {p['motivo']}")

    @staticmethod
    def _parents(rel):
        """Carpetas que contienen a 'rel', de fuera a dentro: a\\b\\c -> "", a, a\\b"""
        parts = rel.split("\\") if rel else []
        return ["\\".join(parts[:i]) for i in range(len(parts))]

    def _scope(self, src, dst, folders):
        """Carpetas que hay que mirar, o None para mirar el origen entero.

        Si una carpeta falta en el origen o en la copia, se mira la que la contiene: ahi se ve
        que la han borrado o que es nueva.
        """
        if folders is None or self.config.backup_type == "full":
            return None
        try:
            if not os.listdir(src) or not os.listdir(dst):
                return None
        except OSError:
            return None
        scope = {}
        for rel, deep in folders.items():
            while rel and not (os.path.isdir(os.path.join(src, rel))
                               and os.path.isdir(os.path.join(dst, rel))):
                rel, deep = os.path.dirname(rel), False
            if not any(self._excluded(p) or p.lower() in SYSTEM_DIRS for p in rel.split("\\")):
                scope[rel] = scope.get(rel, False) or deep
        return {rel: deep for rel, deep in scope.items()
                if not any(scope.get(p) for p in self._parents(rel))}

    def _excluded(self, name):
        low = name.lower()
        return any(fnmatch.fnmatchcase(low, p.lower()) for p in self.config.exclude_patterns)

    def _plan_file(self, src, dst, plan, report):
        st = os.stat(long_path(src))
        report.files, report.size = 1, st.st_size
        try:
            old = os.stat(long_path(dst))
        except FileNotFoundError:
            old = None
        if old is None or self._differs(st.st_size, st.st_mtime, old.st_size, old.st_mtime):
            plan.copies.append((long_path(src), long_path(dst), "", st.st_size, old is not None, True))

    @staticmethod
    def _differs(size_a, time_a, size_b, time_b):
        return size_a != size_b or abs(time_a - time_b) > MTIME_TOLERANCE

    @staticmethod
    def _list(folder, exact=False):
        """{nombre en minusculas: (nombre, es_carpeta, tamano, fecha, es_union)}

        Windows no actualiza el listado de la carpeta mientras un programa mantiene abierto el
        archivo. Con 'exact' se pregunta archivo a archivo.
        """
        out = {}
        with os.scandir(folder) as it:
            for e in it:
                link = e.is_symlink() or e.is_junction()
                try:
                    st = e.stat(follow_symlinks=link)
                except OSError:
                    if not link:
                        raise
                    out[e.name.lower()] = (e.name, True, 0, 0, True)  # enlace roto
                    continue
                is_dir = os.path.isdir(e.path) if link else e.is_dir()
                if exact and not link and not is_dir:
                    try:
                        st = os.stat(e.path)
                    except OSError:
                        pass  # vale lo que dice el listado
                out[e.name.lower()] = (e.name, is_dir, st.st_size, st.st_mtime, link)
        return out

    def _scan(self, src, dst, rel, plan, report, in_db, links, deep=True):
        """Compara una carpeta con su copia y apunta en el plan lo que hay que hacer.

        Sin 'deep' solo entra en las subcarpetas que aun no estan en la copia.
        """
        try:
            entries = self._list(src, exact=True)
        except OSError as e:
            # Sin poder leer el origen no se sabe que falta: su copia no se toca.
            if rel and links and links[-1] == src:
                return  # accesos directos antiguos de Windows (Mi musica, Mis imagenes...)
            report.problem(rel or report.path, _reason(e))
            return
        try:
            existing = self._list(dst)
        except (FileNotFoundError, NotADirectoryError):
            existing = {}
            plan.mkdirs.append((dst, rel))
        except OSError as e:
            report.problem(rel or report.path, f"no se puede leer su copia: {_reason(e)}")
            return

        if "ibdata1" in entries and not in_db:
            in_db = True
            report.notes.append(
                f"{rel or report.name} es una base de datos en marcha. Copiada asi puede no servir "
                "para restaurar: usa la copia que genera su propio programa.")
        self._progress(report.name, "Comparando", report.files, 0)

        subdirs = []
        for key, (name, is_dir, size, mtime, link) in entries.items():
            if (is_dir and key in SYSTEM_DIRS) or self._excluded(name):
                existing.pop(key, None)
                continue
            rel_name = os.path.join(rel, name) if rel else name
            s, d = os.path.join(src, name), os.path.join(dst, name)
            old = existing.pop(key, None)
            if is_dir:
                if link and self._is_loop(s, src):
                    continue
                if old and not old[1]:
                    plan.dest_files += 1
                    plan.deletes.append((d, rel_name))
                if deep or not (old and old[1]):
                    subdirs.append((s, d, rel_name, link))
                continue
            report.files += 1
            report.size += size
            if old and old[1]:
                self._plan_removal(d, rel_name, plan, report)
                old = None
            if old is not None:
                plan.dest_files += 1
            if old is None or self._differs(size, mtime, old[2], old[3]):
                plan.copies.append((s, d, rel_name, size, old is not None, not in_db))

        for name, is_dir, _size, _mtime, _link in existing.values():
            d = os.path.join(dst, name)
            rel_name = os.path.join(rel, name) if rel else name
            if name.endswith(TMP_SUFFIX):
                plan.trash.append(d)
            elif is_dir:
                if name.lower() not in SYSTEM_DIRS and not self._excluded(name):
                    self._plan_removal(d, rel_name, plan, report)
            elif not self._excluded(name):
                plan.dest_files += 1
                plan.deletes.append((d, rel_name))

        for s, d, rel_name, link in subdirs:
            self._scan(s, d, rel_name, plan, report, in_db, links + (s,) if link else links)

    @staticmethod
    def _is_loop(link, parent):
        """Una union que apunta a una carpeta que la contiene se recorreria sin fin."""
        try:
            target = os.path.realpath(link).lower().rstrip("\\")
            here = os.path.realpath(parent).lower().rstrip("\\")
        except OSError:
            return False
        return here == target or here.startswith(target + "\\")

    def _plan_removal(self, folder, rel, plan, report):
        """Una carpeta entera que ya no esta en el origen."""
        plan.rmdirs.append(folder)
        try:
            entries = self._list(folder)
        except OSError as e:
            report.problem(rel, f"no se puede leer su copia: {_reason(e)}")
            return
        for name, is_dir, _size, _mtime, link in entries.values():
            full, rel_name = os.path.join(folder, name), os.path.join(rel, name)
            if is_dir and not link:
                self._plan_removal(full, rel_name, plan, report)
            elif name.endswith(TMP_SUFFIX):
                plan.trash.append(full)
            else:
                plan.dest_files += 1
                plan.deletes.append((full, rel_name))

    # ------------------------------------------------------------------ #
    # Aplicar cambios                                                      #
    # ------------------------------------------------------------------ #

    def _check_space(self, root, needed):
        free = shutil.disk_usage(root).free
        if free - needed < MIN_FREE:
            raise AbortBackup(f"No cabe en el disco: hacen falta {fmt_bytes(needed)} y quedan "
                              f"{fmt_bytes(free)} libres.")

    def _apply(self, plan, report, dst):
        for path in plan.trash:
            try:
                remove_file(path)
            except OSError as e:
                report.problem(os.path.basename(path), _reason(e))

        total, done = len(plan.deletes) + len(plan.copies), 0
        for path, rel in plan.deletes:
            try:
                self._discard(path, rel, report)
                report.deleted += 1
            except OSError as e:
                self._check_alive(dst, e)
                report.problem(rel, f"no se pudo retirar de la copia: {_reason(e)}")
            done += 1
            self._progress(report.name, "Guardando borrados", done, total)
        for folder in reversed(plan.rmdirs):
            try:
                os.rmdir(folder)
            except OSError:
                pass  # queda algo que no se pudo retirar; ya esta avisado

        for path, rel in plan.mkdirs:
            try:
                os.makedirs(path, exist_ok=True)
            except OSError as e:
                self._check_alive(dst, e)
                report.problem(rel, _reason(e))

        retry = []
        for item in plan.copies:
            if not self._copy(item, report, dst, last=False):
                retry.append(item)
            done += 1
            self._progress(report.name, "Copiando", done, total)
        if retry:
            time.sleep(2)  # muchos bloqueos duran un instante
            for item in retry:
                self._copy(item, report, dst, last=True)
        if self.history:
            self.history.commit()

    def _discard(self, path, rel, report):
        if self.history:
            self.history.archive(path, self.stamp, report.name, rel, "borrado")
            report.versions += 1
        else:
            remove_file(path)

    def _copy(self, item, report, dst, last):
        src, target, rel, size, exists, versioned = item
        tmp = target + TMP_SUFFIX
        archived = None
        try:
            before = os.stat(src)
            shutil.copy2(src, tmp)
            if os.stat(tmp).st_mtime_ns != before.st_mtime_ns:
                # Cambio mientras se copiaba: con la fecha de antes, la proxima vez se repite.
                os.utime(tmp, ns=(before.st_atime_ns, before.st_mtime_ns))
            if exists and self.history and versioned and self._due(report.name, rel):
                archived = self.history.archive(target, self.stamp, report.name, rel, "modificado")
            elif exists:
                os.chmod(target, 0o600)  # Windows no sustituye archivos de solo lectura
            os.replace(tmp, target)
        except FileNotFoundError as e:
            self._check_alive(dst, e)
            if archived:
                self.history.undo_archive(archived, target, self.stamp, report.name, rel)
            if os.path.exists(src):
                report.problem(rel or report.path, _reason(e))
            return True  # si no existe, lo han borrado mientras tanto: no es un fallo
        except OSError as e:
            if archived:
                self.history.undo_archive(archived, target, self.stamp, report.name, rel)
            try:
                remove_file(tmp)
            except OSError:
                pass
            self._check_alive(dst, e)
            if last:
                report.problem(rel or report.path, _reason(e))
            return False
        report.versions += 1 if archived else 0
        report.changed += 1 if exists else 0
        report.new += 0 if exists else 1
        report.bytes += size
        return True

    def _due(self, source, rel):
        previous = self.history.last_version(source, rel)
        return previous is None or self.now - previous >= VERSION_GAP

    @staticmethod
    def _check_alive(dst, exc):
        if getattr(exc, "winerror", None) == 112:
            raise AbortBackup("El disco de destino se ha llenado.")
        drive = os.path.splitdrive(dst)[0]
        if not os.path.exists(drive + "\\"):
            raise AbortBackup("El disco de destino se ha desconectado a mitad de la copia.")

    # ------------------------------------------------------------------ #
    # Estado                                                               #
    # ------------------------------------------------------------------ #

    def _progress(self, source, phase, done, total, force=False):
        now = time.monotonic()
        if not force and now - self._last_progress < 0.5:
            return
        self._last_progress = now
        try:
            self._on_progress({"source": source, "phase": phase, "done": done, "total": total})
        except OSError:
            pass

    def _save_result(self, root, result, seconds, only):
        when = datetime.now().isoformat(timespec="seconds")
        old = {s["name"]: s for s in (read_json(STATUS_FILE, {}) or {}).get("sources", [])}
        fresh = {r.name: r.merged(old.get(r.name)) for r in self.reports}
        if only:  # copia parcial: los demas origenes conservan su ultimo resultado
            names = [s["dest"] for s in self.config.sources]
            fresh = {n: fresh.get(n) or old[n] for n in names if n in fresh or n in old}
        overall = ERROR if self.message else max(
            (s["result"] for s in fresh.values()), key=_RANK.get, default=OK)
        write_json(STATUS_FILE, {"when": when, "result": overall, "message": self.message,
                                 "seconds": round(seconds, 1), "root": root,
                                 "sources": list(fresh.values())})
        if result != ERROR:
            try:
                write_json(os.path.join(root, LAST_BACKUP_FILE),
                           {"timestamp": when, "type": self.config.backup_type,
                            "sources": [s["path"] for s in self.config.sources]})
            except OSError as e:
                self.logger.warning(f"No se pudo escribir {LAST_BACKUP_FILE}: {e}")
        self._log_run(when, result, seconds)

    def _log_run(self, when, result, seconds):
        """Historico para la pagina Actividad. Las pasadas sin novedad no se apuntan."""
        total = {k: sum(getattr(r, k) for r in self.reports)
                 for k in ("new", "changed", "deleted", "versions", "bytes", "problem_count")}
        if result == OK and not (total["new"] or total["changed"] or total["deleted"]):
            return
        lines = []
        try:
            with open(RUNS_FILE, encoding="utf-8") as f:
                lines = f.read().splitlines()[-299:]
        except OSError:
            pass
        failed = [r.name for r in self.reports if r.failed]
        small = result == OK and bool(self.changes)
        if small and lines:  # las copias pequenas de una misma hora van en una sola linea
            try:
                last = json.loads(lines[-1])
            except ValueError:
                last = {}
            if last.get("small") and last["when"][:13] == when[:13]:
                lines.pop()
                seconds += last["seconds"]
                total = {k: v + last[k] for k, v in total.items()}
        lines.append(json.dumps({"when": when, "result": result, "seconds": round(seconds, 1),
                                 "message": self.message, "failed": failed, "small": small,
                                 **total}, ensure_ascii=False))
        with open(RUNS_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", action="append", help="nombre de origen (repetible)")
    parser.add_argument("--changes", help="JSON con las carpetas que han cambiado")
    args = parser.parse_args()

    logger = setup_logger()
    config = BackupConfig.load()
    errors = config.validate()
    if errors:
        for e in errors:
            logger.error(f"Configuracion: {e}")
        sys.exit(EXIT_ERROR)

    blocker = ShutdownBlocker()
    blocker.start()
    try:
        code = BackupEngine(config, logger).run(
            only=args.only, changes=read_json(args.changes) if args.changes else None)
    finally:
        blocker.stop()
    sys.exit(code)


if __name__ == "__main__":
    main()
