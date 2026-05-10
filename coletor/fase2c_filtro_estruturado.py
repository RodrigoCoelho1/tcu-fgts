"""
Fase 2c — Filtro estruturado por campos categóricos do TCU.

Depois de descobrir que o campo ENTIDADE identifica univocamente decisões
sobre o FI-FGTS quando contém "Fundo de Investimento do FGTS", fazemos uma
varredura usando ENTIDADE + ASSUNTO + TIPOPROCESSO como sinais primários.

Camadas finais:
  - OURO: ENTIDADE menciona FI-FGTS / Fundo de Investimento do FGTS
  - PRATA: SUMARIO ou ASSUNTO menciona FI-FGTS explicitamente
  - EXPANSAO: qualquer acórdão cujo PROC já apareceu em alguma decisão OURO/PRATA
             (captura a linha do tempo completa dos processos relevantes)

Gera:
  - data/acordaos_relevantes.csv   — lista final
  - data/processos_relevantes.csv  — agrupado por processo TC
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fase1_explora import DATA_DIR, RAW_DIR, ler_csv_robusto  # noqa: E402


# ------------------------------ filtros -------------------------------------- #

# ENTIDADE menciona FI-FGTS de forma inequívoca
RX_ENTIDADE_FIFGTS = re.compile(
    r"Fundo\s+de\s+Investimento\s+(do\s+)?(FGTS|Fundo\s+de\s+Garantia)",
    re.IGNORECASE,
)
# Abreviação também
RX_ENTIDADE_FIFGTS_ABR = re.compile(r"FI[\s\-/]?FGTS", re.IGNORECASE)

# Termos para busca em SUMARIO/ASSUNTO
RX_TERMOS_FIFGTS = re.compile(
    r"FI[\s\-/]?FGTS|"
    r"Fundo\s+de\s+Investimento\s+(do\s+)?FGTS|"
    r"Fundo\s+de\s+Investimento\s+do\s+Fundo\s+de\s+Garantia",
    re.IGNORECASE,
)

# Carteira Administrada do FGTS (segundo escopo do projeto)
RX_CARTEIRA = re.compile(
    r"Carteira[s]?\s+Administrada[s]?.{0,80}?(FGTS|Fundo\s+de\s+Garantia)|"
    r"CA[\s\-]?FGTS",
    re.IGNORECASE | re.DOTALL,
)

# Conta mencionações de FI-FGTS em texto livre (para camada CORPO)
RX_CORPO_FIFGTS = re.compile(
    r"FI[\s\-/]?FGTS|Fundo\s+de\s+Investimento\s+do\s+(FGTS|Fundo\s+de\s+Garantia)",
    re.IGNORECASE,
)
THRESHOLD_CORPO = 3  # ≥3 mencões no VOTO/RELATORIO indicam envolvimento real

# Ativos específicos das Carteiras Administradas do FGTS — captura acórdãos
# que mencionam esses ativos no corpo (≥2 menções), mesmo que não passem
# pelos filtros OURO/PRATA/CARTEIRA.
RX_ATIVOS_CARTEIRA = re.compile(
    r"FII\s+Desenvolvimento\s+Imobili[aá]rio|"
    r"Karagounis",
    re.IGNORECASE,
)
THRESHOLD_ATIVO = 2  # ≥2 menções indicam envolvimento real com o ativo

# FII Porto Maravilha — filtro dedicado
# Captura qualquer acórdão com ENTIDADE/SUMARIO vinculada ao FGTS ou Caixa
# que mencione Porto Maravilha OU o Terreno do Gasômetro (ativo do FII).
RX_PORTO_MARAVILHA = re.compile(
    r"Porto\s+Maravilha|Gas[oô]metro",
    re.IGNORECASE,
)
RX_FGTS_ENTIDADE = re.compile(
    r"FGTS|Fundo\s+de\s+Garantia|Caixa\s+Econ",
    re.IGNORECASE,
)

# Unidades técnicas do TCU especializadas em fiscalização de bancos/fundos
UNIDADES_RELEVANTES = {
    "SECEXFINAN",    # Secretaria de Controle Externo do Sistema Financeiro
    "AUDBANCOS",     # Unidade de Auditoria Especializada em Bancos Públicos
    "AUDFINAN",
}


def normaliza_proc(s: str) -> str:
    if not s or s == "nan":
        return ""
    return re.sub(r"[\s.\-/]", "", str(s))


def unidade_relevante(s: str) -> bool:
    if not s or s == "nan":
        return False
    up = s.upper()
    return any(k in up for k in UNIDADES_RELEVANTES)


def classificar_row(row: pd.Series) -> str | None:
    entidade = str(row.get("ENTIDADE", "") or "")
    sumario = str(row.get("SUMARIO", "") or "")
    assunto = str(row.get("ASSUNTO", "") or "")
    voto = str(row.get("VOTO", "") or "")
    relatorio = str(row.get("RELATORIO", "") or "")

    # OURO — ENTIDADE é literalmente o FI-FGTS
    if RX_ENTIDADE_FIFGTS.search(entidade) or RX_ENTIDADE_FIFGTS_ABR.search(entidade):
        return "ouro"

    # PRATA — SUMARIO ou ASSUNTO menciona FI-FGTS
    if RX_TERMOS_FIFGTS.search(sumario) or RX_TERMOS_FIFGTS.search(assunto):
        return "prata"

    # CARTEIRA — Carteira Administrada do FGTS (segundo escopo)
    if RX_CARTEIRA.search(sumario) or RX_CARTEIRA.search(assunto):
        return "carteira"

    # CORPO — FI-FGTS citado ≥3x no VOTO/RELATORIO
    n_corpo = len(RX_CORPO_FIFGTS.findall(voto)) + len(RX_CORPO_FIFGTS.findall(relatorio))
    if n_corpo >= THRESHOLD_CORPO:
        return "corpo"

    # FII PORTO MARAVILHA
    # Sinal forte: menção explícita no SUMARIO ou ASSUNTO.
    if RX_PORTO_MARAVILHA.search(sumario) or RX_PORTO_MARAVILHA.search(assunto):
        return "porto_maravilha"
    # Sinal fraco: contexto FGTS/Caixa + ≥2 menções no corpo.
    # Threshold ≥2 evita falsos positivos por menção de passagem (ex: FISCOBRAS).
    acordao_txt = str(row.get("ACORDAO", "") or "")
    if RX_FGTS_ENTIDADE.search(entidade) or RX_FGTS_ENTIDADE.search(sumario):
        corpo_all = acordao_txt + voto + relatorio
        if len(RX_PORTO_MARAVILHA.findall(corpo_all)) >= 2:
            return "porto_maravilha"

    # ATIVO — ativo específico de Carteira Administrada citado ≥2x no corpo
    n_ativo = (len(RX_ATIVOS_CARTEIRA.findall(voto))
               + len(RX_ATIVOS_CARTEIRA.findall(relatorio))
               + len(RX_ATIVOS_CARTEIRA.findall(acordao_txt)))
    if n_ativo >= THRESHOLD_ATIVO:
        return "ativo"

    return None


# ------------------------------ main ---------------------------------------- #

def main() -> int:
    print("[fase 2c] Varredura estruturada por ENTIDADE + SUMARIO/ASSUNTO\n")
    arquivos = sorted(RAW_DIR.glob("acordao-completo-*.csv"))

    todos_hits: list[pd.DataFrame] = []
    for arq in arquivos:
        try:
            df = ler_csv_robusto(arq)
        except Exception as e:
            print(f"[aviso] {arq.name}: {e}", file=sys.stderr)
            continue

        if "ENTIDADE" not in df.columns:
            continue

        # Avalia cada linha
        camadas = df.apply(classificar_row, axis=1)
        mask = camadas.notna()
        if mask.any():
            hits = df[mask].copy()
            hits["_camada"] = camadas[mask].values
            hits["_arquivo"] = arq.name
            todos_hits.append(hits)

    if not todos_hits:
        print("[erro] Nenhum hit.", file=sys.stderr)
        return 1

    hits = pd.concat(todos_hits, ignore_index=True, sort=False)
    hits["PROC_NORM"] = hits["PROC"].fillna("").map(normaliza_proc)

    print(f"[info] Passo 1 — hits diretos: {len(hits)}")
    for c in ["ouro", "prata", "carteira", "corpo", "porto_maravilha", "ativo"]:
        print(f"  {c}: {int((hits['_camada']==c).sum())}")

    # ---- Passo 2: expandir pegando todos os acórdãos dos mesmos processos
    procs_relevantes = set(hits["PROC_NORM"].dropna()) - {""}
    print(f"\n[info] {len(procs_relevantes)} processos TC distintos identificados")

    expansao: list[pd.DataFrame] = []
    for arq in arquivos:
        try:
            df = ler_csv_robusto(arq)
        except Exception:
            continue
        if "PROC" not in df.columns:
            continue
        proc_n = df["PROC"].fillna("").astype(str).map(normaliza_proc)
        mask = proc_n.isin(procs_relevantes)
        if mask.any():
            e = df[mask].copy()
            e["PROC_NORM"] = proc_n[mask].values
            e["_arquivo"] = arq.name
            expansao.append(e)

    expanded = pd.concat(expansao, ignore_index=True, sort=False) if expansao else pd.DataFrame()
    print(f"[info] Passo 2 — expansão por processo: {len(expanded)} acórdãos totais")

    # Marca cada linha da expansão: veio do filtro direto (ouro/prata)?
    if len(hits):
        hits_keys = set(hits["KEY"].dropna().astype(str))
    else:
        hits_keys = set()

    def rotular(row: pd.Series) -> str:
        key = str(row.get("KEY", ""))
        if key in hits_keys:
            row_hit = hits[hits["KEY"] == key].iloc[0]
            return str(row_hit["_camada"])
        return "contexto"

    expanded["_camada"] = expanded.apply(rotular, axis=1)

    # Ordena por processo × data
    if "DATASESSAO" in expanded.columns:
        expanded["_DT"] = pd.to_datetime(
            expanded["DATASESSAO"], errors="coerce", dayfirst=True
        )
        expanded = expanded.sort_values(["PROC_NORM", "_DT"]).reset_index(drop=True)
        expanded = expanded.drop(columns=["_DT"])

    # ---- Salvar
    saida_lista = DATA_DIR / "acordaos_relevantes.csv"
    expanded.to_csv(saida_lista, index=False, encoding="utf-8-sig")
    print(f"\n[ok] {len(expanded)} acórdãos salvos em {saida_lista.name}")

    # ---- Relatório por processo
    print("\n" + "=" * 90)
    print("PROCESSOS IDENTIFICADOS")
    print("=" * 90)

    grupos = expanded.groupby("PROC_NORM", sort=False)
    print(f"{'Processo':<22} {'#ac':>4} {'relator':<22} "
          f"{'entidade (curta)':<30} {'tipo':<18}")
    print("-" * 100)
    for proc_norm, g in grupos:
        proc = g["PROC"].iloc[0].strip() if g["PROC"].notna().any() else "?"
        n = len(g)
        rel = str(g["RELATOR"].iloc[0])[:20] if "RELATOR" in g.columns else "?"
        ent = str(g["ENTIDADE"].iloc[0])[:28] if "ENTIDADE" in g.columns else "?"
        tipo = str(g["TIPOPROCESSO"].iloc[0])[:16] if "TIPOPROCESSO" in g.columns else "?"
        print(f"{proc:<22} {n:>4} {rel:<22} {ent:<30} {tipo:<18}")

    # Agrupado para linha do tempo
    print("\n" + "=" * 90)
    print("LINHAS DO TEMPO (primeiros 20 processos)")
    print("=" * 90)
    for i, (proc_norm, g) in enumerate(grupos):
        if i >= 20:
            print(f"\n... (+{len(grupos) - 20} processos adicionais)")
            break
        proc = g["PROC"].iloc[0].strip() if g["PROC"].notna().any() else "?"
        print(f"\n📁 {proc}  ({len(g)} acórdãos)")
        for _, r in g.iterrows():
            num = r.get("NUMACORDAO", "?")
            ano = r.get("ANOACORDAO", "?")
            col = str(r.get("COLEGIADO", "?"))[:12]
            dt = r.get("DATASESSAO", "?")
            camada = str(r.get("_camada", "?"))
            sumario = str(r.get("SUMARIO", ""))
            if not sumario or sumario == "nan":
                sumario = str(r.get("ASSUNTO", ""))
            sumario = sumario[:75].replace("\n", " ")
            icon = {"ouro": "🏆", "prata": "🥈", "carteira": "🏘️",
                    "corpo": "📖", "contexto": "📎"}.get(camada, "?")
            print(f"   {icon} Ac {num:>6}/{ano} {dt:>10} {col:<12} {sumario}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
