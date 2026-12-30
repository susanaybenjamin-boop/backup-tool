import os
import sys
import tempfile

# Antes de importar nada: los tests nunca tocan la configuracion ni los logs reales.
os.environ["APPDATA"] = tempfile.mkdtemp(prefix="backuptool-tests-")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
