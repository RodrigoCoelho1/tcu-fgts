"""
Fase 1 — Exploração/reconhecimento: descobre quantas decisões do TCU mencionam
FI-FGTS ou Carteiras Administradas do FGTS.

Estratégia econômica para a Fase 1:
  - Baixa o índice mestre `jurisprudencia-arquivos.csv` do TCU
  - Baixa todas as bases curadas pequenas (Jurisprudência Selecionada, Súmulas,
    Respostas a Consultas, Boletins) — total ~125 MB
  - Aplica os filtros em duas camadas (estrito / amplo)
  - Relatório: contagem por base, por ano, amostras de hits
  - Salva `data/fase1_hits.csv` para você validar antes de expandir o acervo

A Fase 2 fará o download completo dos ~4-5 GB de CSVs de Acórdãos (1992-2026).

Uso:
    uv run python coletor/fase1_explora.py
"""

from __future__ import annotations

import io
import re
import sys
from collections import defaultdict
from pathlib import Path

import httpx
import pandas as pd

# --------------------------------------------------------------------------- #
# Configuração
# --------------------------------------------------------------------------- #

INDICE_MESTRE = (
    "https://sites.tcu.gov.br/dados-abertos/jurisprudencia/"
    "arquivos/jurisprudencia-arquivos.csv"
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
DATA_DIR.mkdir(parents=True, exist_ok=True)
RAW_DIR.mkdir(parents=True, exist_ok=True)

HTTP_TIMEOUT = 120.0
USER_AGENT = "tcu-fgts-coletor/0.1 (pesquisa de jurisprudencia sobre FI-FGTS)"

# Bases a baixar na Fase 1 (todas exceto "Acórdãos", que é grande demais)
BASES_FASE1 = {
    "Jurisprudência Selecionada",
    "Súmulas",
    "Respostas a Consultas",
    "Boletim de Jurisprudência",
    "Boletim de Pessoal",
    "Informativo de Licitações e Contratos",
}

# --------------------------------------------------------------------------- #
# Filtros: camada estrita (alta precisão) e ampla (fronteira)
# --------------------------------------------------------------------------- #

# Estratégia de filtro:
#
# Uma decisão é RELEVANTE quando é sobre FI-FGTS / Carteira Administrada do FGTS,
# não apenas quando cita esses termos. Validação empírica (Acórdão 3016/2020 vs
# 877/2020) mostrou que:
#   - Decisão-tema: menciona FI-FGTS 10+ vezes no voto/texto
#   - Citação tangencial (precedente): menciona 1 vez no voto
#
# Por isso classificamos por CONTAGEM de menções, não por presença booleana.
#
# Camadas:
#   - OURO  : termo aparece em campos curados (ENUNCIADO, INDEXACAO, TEMA,
#             SUBTEMA, TIPOPROCESSO) — sempre relevante, o TCU já categorizou.
#   - PRATA : termo aparece >= 3 vezes no corpo longo (EXCERTO/TEXTO). Alta
#             probabilidade de ser tema central do documento.
#   - BRONZE: 1-2 menções no corpo longo. Provavelmente citação tangencial —
#             fica oculto por padrão no site, ativável por filtro.

# Termos específicos do FI-FGTS (sem ambiguidade com o Fundo de Garantia)
TERMOS_FI_FGTS = [
    r"FI[\s\-/]?FGTS",
    r"Fundo\s+de\s+Investimento\s+(do\s+)?FGTS",
]

# Carteira(s) Administrada(s) — depende de coocorrência com FGTS na mesma célula
TERMOS_CARTEIRA = [
    r"Carteiras?\s+Administradas?",
    r"CA[\s\-]?FGTS",
]

# Campos considerados "curados" — match aqui = camada OURO
CAMPOS_CURADOS = {
    "ENUNCIADO", "INDEXACAO", "INDEXADORESCONSOLIDADOS",
    "TEMA", "SUBTEMA", "AREA", "TIPOPROCESSO",
    "TITULO",
}

# Campos considerados "corpo longo" — match aqui precisa passar por contagem
CAMPOS_CORPO = {"EXCERTO", "TEXTOACORDAO", "TEXTOINFO", "VOTO", "RELATORIO"}

# Threshold: número mínimo de menções no corpo para classificar como PRATA
THRESHOLD_PRATA = 3

RX_FI_FGTS = [re.compile(p, re.IGNORECASE) for p in TERMOS_FI_FGTS]
RX_CARTEIRA = [re.compile(p, re.IGNORECASE) for p in TERMOS_CARTEIRA]
RX_FGTS_LITERAL = re.compile(r"\bFGTS\b", re.IGNORECASE)


def contar_mencoes(texto: str, regexes: list[re.Pattern]) -> int:
    if not texto or texto == "nan":
        return 0
    return sum(len(rx.findall(texto)) for rx in regexes)


def classificar_linha(row: pd.Series, colunas: list[str]) -> tuple[str | None, dict]:
    """
    Retorna (camada, métricas) onde camada ∈ {'ouro', 'prata', 'bronze', None}.

    Lógica:
      OURO   — FI-FGTS em campo curado, OU Carteira+FGTS em campo curado
      PRATA  — >= 3 menções de FI-FGTS no corpo longo, OU Carteira+FGTS >=2 no corpo
      BRONZE — 1-2 menções de FI-FGTS no corpo longo
    """
    total_fi_curado = 0
    total_fi_corpo = 0
    carteira_em_curado = False
    carteira_em_corpo = 0
    fgts_no_documento = False

    for col in colunas:
        val = row.get(col)
        if val is None:
            continue
        texto = str(val)
        if not texto or texto == "nan":
            continue

        n_fi = contar_mencoes(texto, RX_FI_FGTS)
        n_cart = contar_mencoes(texto, RX_CARTEIRA)

        if col.upper() in CAMPOS_CURADOS:
            total_fi_curado += n_fi
            if n_cart and RX_FGTS_LITERAL.search(texto):
                carteira_em_curado = True
        elif col.upper() in CAMPOS_CORPO:
            total_fi_corpo += n_fi
            if n_cart and RX_FGTS_LITERAL.search(texto):
                carteira_em_corpo += n_cart
        # Demais colunas (KEY, datas, relator) não contam.

        if not fgts_no_documento and RX_FGTS_LITERAL.search(texto):
            fgts_no_documento = True

    metricas = dict(
        fi_curado=total_fi_curado,
        fi_corpo=total_fi_corpo,
        carteira_curado=carteira_em_curado,
        carteira_corpo=carteira_em_corpo,
    )

    # OURO: qualquer menção curada de FI-FGTS ou Carteira Administrada+FGTS
    if total_fi_curado > 0 or carteira_em_curado:
        return "ouro", metricas

    # PRATA: corpo longo com repetição → tema central
    if total_fi_corpo >= THRESHOLD_PRATA:
        return "prata", metricas
    if carteira_em_corpo >= 2:
        return "prata", metricas

    # BRONZE: 1-2 menções no corpo → provavelmente citação tangencial
    if total_fi_corpo >= 1 or carteira_em_corpo >= 1:
        return "bronze", metricas

    return None, metricas


# --------------------------------------------------------------------------- #
# Download
# --------------------------------------------------------------------------- #

def baixar_indice(client: httpx.Client) -> pd.DataFrame:
    print(f"[info] Baixando índice mestre {INDICE_MESTRE}")
    r = client.get(INDICE_MESTRE)
    r.raise_for_status()
    # A primeira linha é a data de atualização; a segunda é o header.
    linhas = r.text.strip().split("\n")
    data_atualizacao = linhas[0].strip()
    print(f"[info] Índice atualizado em: {data_atualizacao}")
    csv_texto = "\n".join(linhas[1:])
    df = pd.read_csv(io.StringIO(csv_texto))
    df.columns = [c.strip().upper() for c in df.columns]
    return df


def baixar_arquivo(client: httpx.Client, url: str) -> Path:
    nome = url.rsplit("/", 1)[-1]
    destino = RAW_DIR / nome
    if destino.exists() and destino.stat().st_size > 0:
        kb = destino.stat().st_size // 1024
        print(f"[cache] {nome} ({kb:,} KB)")
        return destino

    print(f"[baixando] {nome}")
    with client.stream("GET", url) as r:
        r.raise_for_status()
        with destino.open("wb") as f:
            for chunk in r.iter_bytes(chunk_size=64 * 1024):
                f.write(chunk)
    kb = destino.stat().st_size // 1024
    print(f"[ok]       {nome} ({kb:,} KB)")
    return destino


def ler_csv_robusto(path: Path) -> pd.DataFrame:
    """
    CSVs do TCU vêm em latin-1 com separador '|' e aspas duplas '"' como quote.
    Campos de texto contêm HTML com "" escapado.
    """
    tentativas = [
        dict(encoding="utf-8-sig", sep="|", quotechar='"', engine="python"),
        dict(encoding="utf-8", sep="|", quotechar='"', engine="python"),
        dict(encoding="latin-1", sep="|", quotechar='"', engine="python"),
        dict(encoding="utf-8-sig", sep="|", quotechar='"', engine="python",
             on_bad_lines="skip"),
    ]
    ultimo_erro: Exception | None = None
    for kwargs in tentativas:
        try:
            # low_memory só é aceito pelo engine 'c'
            if kwargs.get("engine") != "python":
                kwargs = {**kwargs, "low_memory": False}
            df = pd.read_csv(path, dtype=str, **kwargs)
            if df.shape[1] >= 2:
                return df
        except Exception as e:
            ultimo_erro = e
    raise RuntimeError(f"Não consegui ler {path.name}: {ultimo_erro}")


# --------------------------------------------------------------------------- #
# Filtragem
# --------------------------------------------------------------------------- #

def filtrar_dataframe(df: pd.DataFrame, base_nome: str) -> pd.DataFrame:
    """Aplica o classificador linha-a-linha, olhando campos curados vs corpo."""
    cols_texto = [
        c for c in df.columns
        if not pd.api.types.is_numeric_dtype(df[c])
        and not pd.api.types.is_bool_dtype(df[c])
        and not pd.api.types.is_datetime64_any_dtype(df[c])
    ]
    if not cols_texto:
        return df.iloc[0:0].copy()

    camadas: list[str | None] = []
    fi_curado: list[int] = []
    fi_corpo: list[int] = []
    cart_curado: list[bool] = []
    cart_corpo: list[int] = []

    for _, row in df.iterrows():
        camada, met = classificar_linha(row, cols_texto)
        camadas.append(camada)
        fi_curado.append(met["fi_curado"])
        fi_corpo.append(met["fi_corpo"])
        cart_curado.append(met["carteira_curado"])
        cart_corpo.append(met["carteira_corpo"])

    df = df.copy()
    df["_camada"] = camadas
    df["_fi_curado"] = fi_curado
    df["_fi_corpo"] = fi_corpo
    df["_cart_curado"] = cart_curado
    df["_cart_corpo"] = cart_corpo
    df["_base"] = base_nome

    hits = df[df["_camada"].notna()].reset_index(drop=True)
    return hits


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def main() -> int:
    with httpx.Client(
        timeout=HTTP_TIMEOUT,
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
    ) as client:
        indice = baixar_indice(client)
        print(f"[info] {len(indice)} entradas no índice")
        print(f"[info] Bases: {sorted(indice['BASE'].unique())}")

        alvo = indice[indice["BASE"].isin(BASES_FASE1)].copy()
        tamanho_total_str = ", ".join(
            f"{b}({len(g)})" for b, g in alvo.groupby("BASE")
        )
        print(f"[info] Baixando para Fase 1: {tamanho_total_str}")

        paths: list[tuple[str, Path]] = []
        for _, row in alvo.iterrows():
            try:
                p = baixar_arquivo(client, row["ARQUIVO"])
                paths.append((row["BASE"], p))
            except Exception as e:
                print(f"[aviso] falha em {row['ARQUIVO']}: {e}", file=sys.stderr)

    # --------------------------------------------------------------------- #
    # Leitura + filtragem
    # --------------------------------------------------------------------- #
    hits_todos: list[pd.DataFrame] = []
    resumo_por_base: dict[str, tuple[int, int, int, int]] = {}
    # base -> (linhas, ouro, prata, bronze)

    for base, path in paths:
        try:
            df = ler_csv_robusto(path)
        except Exception as e:
            print(f"[aviso] leitura falhou {path.name}: {e}", file=sys.stderr)
            continue

        print(f"\n[{base}] {path.name}: {len(df):,} linhas, {df.shape[1]} cols")

        hits = filtrar_dataframe(df, base)
        n_o = int((hits["_camada"] == "ouro").sum()) if len(hits) else 0
        n_p = int((hits["_camada"] == "prata").sum()) if len(hits) else 0
        n_b = int((hits["_camada"] == "bronze").sum()) if len(hits) else 0
        resumo_por_base[f"{base} ({path.name})"] = (len(df), n_o, n_p, n_b)
        print(f"  → ouro={n_o}  prata={n_p}  bronze={n_b}")
        if len(hits):
            hits_todos.append(hits)

    # --------------------------------------------------------------------- #
    # Relatório consolidado
    # --------------------------------------------------------------------- #
    print("\n" + "=" * 80)
    print("RESUMO POR BASE")
    print("=" * 80)
    print(f"{'Base / arquivo':<55} {'linhas':>8} {'ouro':>6} {'prata':>6} {'bronze':>7}")
    print("-" * 85)
    for base, (n, o, p, b) in resumo_por_base.items():
        print(f"{base[:53]:<55} {n:>8,} {o:>6} {p:>6} {b:>7}")

    if not hits_todos:
        print("\n[aviso] Nenhum hit encontrado.")
        return 0

    consolidado = pd.concat(hits_todos, ignore_index=True, sort=False)
    print(f"\n[TOTAL] {len(consolidado)} decisões marcadas — "
          f"ouro={int((consolidado['_camada']=='ouro').sum())}, "
          f"prata={int((consolidado['_camada']=='prata').sum())}, "
          f"bronze={int((consolidado['_camada']=='bronze').sum())}")

    # Distribuição por ano, se houver coluna identificável
    col_ano = None
    for c in consolidado.columns:
        if c.lower() in {"ano", "anoacordao", "ano_acordao", "ano_sessao"}:
            col_ano = c
            break
    if col_ano:
        print(f"\nDistribuição por {col_ano}:")
        print(consolidado[col_ano].value_counts().sort_index().to_string())

    # Salva
    saida = DATA_DIR / "fase1_hits.csv"
    consolidado.to_csv(saida, index=False, encoding="utf-8-sig")
    print(f"\n[ok] Hits salvos em {saida}")
    print(f"    Abra no Excel para revisar. Colunas com '_match' e '_base'")
    print(f"    identificam a camada e a origem de cada hit.")

    # Amostras por camada
    for camada in ["ouro", "prata", "bronze"]:
        sub = consolidado[consolidado["_camada"] == camada]
        if len(sub) == 0:
            continue
        print(f"\n--- Amostras {camada.upper()} ({len(sub)} total, "
              f"mostrando {min(3, len(sub))}) ---")
        for _, row in sub.head(3).iterrows():
            print(f"\n  [{camada}] Ac {row.get('NUMACORDAO','?')}/"
                  f"{row.get('ANOACORDAO','?')}  "
                  f"fi_curado={row['_fi_curado']}  fi_corpo={row['_fi_corpo']}")
            enunciado = str(row.get("ENUNCIADO", "") or "").strip()
            if enunciado and enunciado != "nan":
                print(f"    ENUNCIADO: {enunciado[:220]}")
            tema = str(row.get("TEMA", "") or "").strip()
            subtema = str(row.get("SUBTEMA", "") or "").strip()
            if tema and tema != "nan":
                print(f"    TEMA/SUBTEMA: {tema} / {subtema}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
