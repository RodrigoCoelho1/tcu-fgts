"""
Fase 2b — Agrupamento por número de processo TC.

Estratégia:
  1. Lista as 12 decisões confirmadas pelo usuário como relevantes
  2. Descobre o número do processo (campo PROC) de cada uma
  3. Volta à base completa de Acórdãos 2007-2026 e puxa TODOS os acórdãos
     que pertencem a esses processos
  4. Gera data/fase2b_processos.csv com a linha do tempo completa
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fase1_explora import DATA_DIR, RAW_DIR, ler_csv_robusto  # noqa: E402

# 12 acórdãos que o usuário confirmou como relevantes
APROVADOS = [
    ("210", "2008"),
    ("2415", "2012"),
    ("2526", "2012"),
    ("1052", "2014"),
    ("3511", "2014"),
    ("1329", "2016"),
    ("370", "2016"),
    ("870", "2016"),
    ("2757", "2018"),
    ("1232", "2019"),
    ("3016", "2020"),
    ("3150", "2021"),
]


def normaliza_proc(s: str) -> str:
    """Remove espaços e pontuação para comparar números de processo."""
    if not s or s == "nan":
        return ""
    return re.sub(r"[\s.\-/]", "", str(s))


def main() -> int:
    # Passo 1: descobrir o PROC de cada aprovado
    hits = pd.read_csv(
        DATA_DIR / "fase2_hits.csv",
        dtype=str,
        encoding="utf-8-sig",
    )
    aprovados_set = {(n, a) for n, a in APROVADOS}
    aprovados_df = hits[
        hits.apply(
            lambda r: (str(r["NUMACORDAO"]), str(r["ANOACORDAO"])) in aprovados_set,
            axis=1,
        )
    ].copy()
    print(f"[info] {len(aprovados_df)} aprovados localizados nos hits da Fase 2")

    # Extrai os processos (PROC) distintos
    procs = (
        aprovados_df["PROC"]
        .dropna()
        .map(str)
        .str.strip()
        .unique()
        .tolist()
    )
    print(f"\n[info] Processos TC distintos dos 12 aprovados: {len(procs)}")
    for p in sorted(procs):
        # Quais acórdãos aprovados estão neste processo?
        sub = aprovados_df[aprovados_df["PROC"].str.strip() == p]
        acs = [f"Ac {r['NUMACORDAO']}/{r['ANOACORDAO']}" for _, r in sub.iterrows()]
        print(f"  {p:25}  → {', '.join(acs)}")

    procs_norm = {normaliza_proc(p) for p in procs}

    # Passo 2: varrer a base completa e trazer todos os acórdãos desses processos
    print(f"\n[info] Varrendo base completa para todos os acórdãos desses "
          f"{len(procs)} processos...")
    todos_hits: list[pd.DataFrame] = []
    arquivos = sorted(RAW_DIR.glob("acordao-completo-*.csv"))
    for arq in arquivos:
        try:
            df = ler_csv_robusto(arq)
        except Exception as e:
            print(f"[aviso] {arq.name}: {e}", file=sys.stderr)
            continue

        if "PROC" not in df.columns:
            continue

        proc_norm = df["PROC"].fillna("").astype(str).map(normaliza_proc)
        mask = proc_norm.isin(procs_norm)
        hit = df[mask].copy()
        if len(hit):
            hit["_arquivo"] = arq.name
            todos_hits.append(hit)
            print(f"  {arq.name}: +{len(hit)} acórdãos desses processos")

    if not todos_hits:
        print("[erro] Nenhum acórdão encontrado.", file=sys.stderr)
        return 1

    consolidado = pd.concat(todos_hits, ignore_index=True, sort=False)
    consolidado["PROC_NORM"] = consolidado["PROC"].fillna("").map(normaliza_proc)

    # Ordena por processo e depois por data
    if "DATASESSAO" in consolidado.columns:
        consolidado["_DT"] = pd.to_datetime(
            consolidado["DATASESSAO"], errors="coerce", dayfirst=True
        )
        consolidado = consolidado.sort_values(["PROC_NORM", "_DT"]).reset_index(drop=True)
        consolidado = consolidado.drop(columns=["_DT"])

    print(f"\n[TOTAL] {len(consolidado)} acórdãos pertencem aos processos aprovados")

    # Resumo por processo
    print("\n" + "=" * 75)
    print("LINHA DO TEMPO POR PROCESSO")
    print("=" * 75)
    for proc, grupo in consolidado.groupby("PROC_NORM", sort=False):
        proc_original = grupo["PROC"].iloc[0]
        print(f"\n  Processo {proc_original}  ({len(grupo)} acórdãos)")
        for _, r in grupo.iterrows():
            num = r.get("NUMACORDAO", "?")
            ano = r.get("ANOACORDAO", "?")
            col = str(r.get("COLEGIADO", "?"))[:15]
            dt = r.get("DATASESSAO", "?")
            sumario = str(r.get("SUMARIO", ""))[:100].replace("\n", " ")
            print(f"    Ac {num:>6}/{ano}  {dt:>10}  {col:<15}  {sumario}")

    saida = DATA_DIR / "fase2b_processos.csv"
    consolidado.to_csv(saida, index=False, encoding="utf-8-sig")
    print(f"\n[ok] salvo em {saida}")
    print(f"[ok] {consolidado['PROC_NORM'].nunique()} processos, "
          f"{len(consolidado)} acórdãos totais")

    return 0


if __name__ == "__main__":
    sys.exit(main())
