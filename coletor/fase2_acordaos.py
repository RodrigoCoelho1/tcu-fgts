"""
Fase 2 — Acervo completo de Acórdãos do TCU.

Baixa os CSVs anuais de acórdãos de 2007 até o ano corrente e aplica o mesmo
classificador em 3 camadas (ouro / prata / bronze) desenvolvido na Fase 1.

Início em 2007: o FI-FGTS foi criado pela Lei 11.491/2007, então é razoável
iniciar o recorte aí. O usuário pode ajustar ANO_INICIO abaixo se quiser
o acervo histórico completo (desde 1992).

Uso:
    uv run python coletor/fase2_acordaos.py

Output:
    data/raw/acordao-completo-AAAA.csv  (um por ano)
    data/fase2_hits.csv                  (decisões classificadas)
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import httpx
import pandas as pd

# Reusa toda a lógica de classificação da Fase 1
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fase1_explora import (  # noqa: E402
    DATA_DIR,
    HTTP_TIMEOUT,
    INDICE_MESTRE,
    RAW_DIR,
    USER_AGENT,
    baixar_arquivo,
    filtrar_dataframe,
    ler_csv_robusto,
)

ANO_INICIO = 2007   # Criação do FI-FGTS (Lei 11.491/2007)
ANO_FIM = None      # None = até o ano mais recente disponível


def baixar_indice(client: httpx.Client) -> pd.DataFrame:
    print(f"[info] Baixando índice {INDICE_MESTRE}")
    r = client.get(INDICE_MESTRE)
    r.raise_for_status()
    linhas = r.text.strip().split("\n")
    csv_texto = "\n".join(linhas[1:])
    df = pd.read_csv(io.StringIO(csv_texto))
    df.columns = [c.strip().upper() for c in df.columns]
    df["ANO"] = pd.to_numeric(df["ANO"], errors="coerce")
    return df


def main() -> int:
    with httpx.Client(
        timeout=HTTP_TIMEOUT,
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
    ) as client:
        indice = baixar_indice(client)
        alvo = indice[
            (indice["BASE"] == "Acórdãos")
            & (indice["ANO"] >= ANO_INICIO)
        ].copy()
        if ANO_FIM is not None:
            alvo = alvo[alvo["ANO"] <= ANO_FIM]
        alvo = alvo.sort_values("ANO").reset_index(drop=True)

        print(f"[info] Vai baixar {len(alvo)} arquivos de Acórdãos "
              f"({int(alvo['ANO'].min())}–{int(alvo['ANO'].max())})")
        total_mb = 0.0
        for _, row in alvo.iterrows():
            tam = str(row["TAMANHO"]).strip()
            try:
                mb = float(tam.replace("MB", "").replace("KB", "").strip())
                if "KB" in tam:
                    mb /= 1024
            except Exception:
                mb = 0
            total_mb += mb
        print(f"[info] Tamanho total estimado: {total_mb:,.0f} MB")

        paths: list[tuple[int, Path]] = []
        for _, row in alvo.iterrows():
            ano = int(row["ANO"])
            try:
                p = baixar_arquivo(client, row["ARQUIVO"])
                paths.append((ano, p))
            except Exception as e:
                print(f"[aviso] falha em {row['ARQUIVO']}: {e}", file=sys.stderr)

    # Leitura + filtragem
    hits_todos: list[pd.DataFrame] = []
    resumo: list[tuple[int, int, int, int, int]] = []

    for ano, path in paths:
        try:
            df = ler_csv_robusto(path)
        except Exception as e:
            print(f"[aviso] leitura falhou {path.name}: {e}", file=sys.stderr)
            continue

        hits = filtrar_dataframe(df, f"Acórdãos {ano}")
        n_o = int((hits["_camada"] == "ouro").sum()) if len(hits) else 0
        n_p = int((hits["_camada"] == "prata").sum()) if len(hits) else 0
        n_b = int((hits["_camada"] == "bronze").sum()) if len(hits) else 0
        resumo.append((ano, len(df), n_o, n_p, n_b))
        print(f"[{ano}] {len(df):>6,} linhas → ouro={n_o:>3}  prata={n_p:>3}  bronze={n_b:>4}")
        if len(hits):
            hits_todos.append(hits)

    # Relatório
    print("\n" + "=" * 70)
    print("RESUMO POR ANO")
    print("=" * 70)
    print(f"{'ano':>6} {'linhas':>10} {'ouro':>6} {'prata':>6} {'bronze':>8}")
    print("-" * 50)
    for ano, n, o, p, b in resumo:
        print(f"{ano:>6} {n:>10,} {o:>6} {p:>6} {b:>8}")
    tot_n = sum(n for _, n, _, _, _ in resumo)
    tot_o = sum(o for _, _, o, _, _ in resumo)
    tot_p = sum(p for _, _, _, p, _ in resumo)
    tot_b = sum(b for _, _, _, _, b in resumo)
    print("-" * 50)
    print(f"{'TOTAL':>6} {tot_n:>10,} {tot_o:>6} {tot_p:>6} {tot_b:>8}")

    if not hits_todos:
        print("\n[aviso] Nenhum hit encontrado.")
        return 0

    consolidado = pd.concat(hits_todos, ignore_index=True, sort=False)
    saida = DATA_DIR / "fase2_hits.csv"
    consolidado.to_csv(saida, index=False, encoding="utf-8-sig")
    print(f"\n[ok] {len(consolidado)} decisões marcadas salvas em {saida}")

    # Distribuição por camada × ano
    col_ano = next(
        (c for c in consolidado.columns
         if c.lower() in {"anoacordao", "ano", "ano_acordao"}),
        None,
    )
    if col_ano:
        print("\nDistribuição por ano × camada:")
        pivot = (
            consolidado.groupby([col_ano, "_camada"])
            .size()
            .unstack(fill_value=0)
        )
        print(pivot.to_string())

    # Amostras ouro + prata
    for camada in ["ouro", "prata"]:
        sub = consolidado[consolidado["_camada"] == camada]
        if len(sub) == 0:
            continue
        print(f"\n--- {min(5, len(sub))} amostras {camada.upper()} "
              f"(de {len(sub)} total) ---")
        for _, row in sub.head(5).iterrows():
            num = row.get("NUMACORDAO", "?")
            ano = row.get("ANOACORDAO", "?")
            col = row.get("COLEGIADO", "?")
            rel = row.get("RELATOR") or row.get("AUTORTESE") or "?"
            print(f"\n  Ac {num}/{ano} - {col} (Rel. {rel})  "
                  f"fi_curado={row['_fi_curado']} fi_corpo={row['_fi_corpo']}")
            for c in ["TEMA", "SUBTEMA", "ENUNCIADO", "SUMARIO"]:
                v = row.get(c)
                if v is not None and str(v).strip() not in ("", "nan"):
                    print(f"    {c}: {str(v)[:250]}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
