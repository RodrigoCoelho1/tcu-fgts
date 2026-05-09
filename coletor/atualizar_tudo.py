"""Pipeline mensal: rebuild base TCU + coletor CGU incremental.

Roda no GitHub Actions, fluxo simplificado:
  1. Rebuild data/acervo.db a partir de data/tcu.db (se existir, schema novo)
  2. Coletor CGU (no-op se PORTAL_TRANSPARENCIA_KEY não setada)

A coleta TCU completa (rebuild de tcu.db a partir de dados-abertos do TCU)
é mantida nos scripts coletor/fase*.py — pode ser reativada num passo futuro
se Rodrigo quiser pipeline TCU também automatizado mensalmente.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(cmd: list[str]) -> int:
    print(f"\n$ {' '.join(cmd)}")
    return subprocess.call(cmd, cwd=str(ROOT))


def main() -> int:
    rc = run([sys.executable, "coletor/migrate_to_v2.py"])
    if rc != 0:
        return rc
    rc = run([sys.executable, "coletor/cgu_collector.py"])
    return rc


if __name__ == "__main__":
    sys.exit(main())
