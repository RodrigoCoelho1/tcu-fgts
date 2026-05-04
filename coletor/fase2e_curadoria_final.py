"""
Fase 2e — Curadoria final dos acórdãos relevantes.

Lê data/acordaos_relevantes.csv e exclui os 5 processos descartados na
revisão manual (PAC geral, FAT, BNDES-JBS, BRT Campinas, PC FGTS geral).

Saída: data/acordaos_definitivos.csv (base de trabalho para Fase 3)
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fase1_explora import DATA_DIR  # noqa: E402
from fase2c_filtro_estruturado import normaliza_proc  # noqa: E402

# Processos descartados na revisão manual (Abr/2026)
PROCESSOS_EXCLUIDOS = {
    "027.527/2007-8",   # PAC geral - Casa Civil
    "034.277/2016-1",   # PC FAT (não FGTS)
    "017.019/2017-6",   # BNDES × J&F/JBS
    "008.102/2019-8",   # Fiscobras BRT Campinas
    "001.337/2016-5",   # PC FGTS puro (sobrestamento)
    "012.688/2018-5",   # FISCOBRAS 2018 — ETE Vargem Limpa, Bauru-SP (falso positivo porto_maravilha)
}


def main() -> int:
    src = DATA_DIR / "acordaos_relevantes.csv"
    df = pd.read_csv(src, dtype=str, encoding="utf-8-sig")
    n_total = len(df)

    excluidos_norm = {normaliza_proc(p) for p in PROCESSOS_EXCLUIDOS}
    mask_keep = ~df["PROC_NORM"].isin(excluidos_norm)
    kept = df[mask_keep].copy()
    removed = df[~mask_keep]

    print(f"[info] Total candidatos: {n_total}")
    print(f"[info] Excluídos: {len(removed)} acórdãos de "
          f"{len(PROCESSOS_EXCLUIDOS)} processos")
    print("\nProcessos descartados:")
    for proc, g in removed.groupby("PROC", sort=False):
        print(f"  {proc.strip():25} ({len(g)} acórdãos)")
        for _, r in g.iterrows():
            print(f"    - Ac {r['NUMACORDAO']}/{r['ANOACORDAO']}  "
                  f"[{r.get('_camada', '?')}]")

    print(f"\n[ok] Definitivos: {len(kept)} acórdãos em "
          f"{kept['PROC_NORM'].nunique()} processos")

    saida = DATA_DIR / "acordaos_definitivos.csv"
    kept.to_csv(saida, index=False, encoding="utf-8-sig")
    print(f"[ok] salvo em {saida}")

    # Sumário por camada
    print("\nPor camada:")
    for c, n in kept["_camada"].value_counts().items():
        print(f"  {c}: {n}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
