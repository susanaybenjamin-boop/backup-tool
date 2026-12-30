"""Configuracion de logging con rotacion de archivos."""

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from constants import LOG_FILE

FORMAT = logging.Formatter("%(asctime)s | %(levelname)-7s | %(module)s | %(message)s",
                           datefmt="%Y-%m-%d %H:%M:%S")


class _SharedFileHandler(RotatingFileHandler):
    """Suelta el archivo tras cada linea.

    Escriben varios procesos a la vez y Windows no deja rotar un archivo que otro tiene
    abierto: en la 1.0 la rotacion fallaba y se perdian registros.
    """

    def emit(self, record):
        super().emit(record)
        self.acquire()
        try:
            if self.stream:
                self.stream.close()
                self.stream = None
        finally:
            self.release()

    def doRollover(self):
        try:
            super().doRollover()
        except OSError:
            pass  # otro proceso esta escribiendo; se rotara en la proxima linea

    def handleError(self, record):
        if sys.stderr:
            super().handleError(record)


def setup_logger(name="backup_tool", path=LOG_FILE):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    logger = logging.getLogger(name)
    if not logger.handlers:
        logger.setLevel(logging.INFO)
        handler = _SharedFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=3,
                                     encoding="utf-8", delay=True)
        handler.setFormatter(FORMAT)
        logger.addHandler(handler)
    return logger
