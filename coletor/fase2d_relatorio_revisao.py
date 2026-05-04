"""
Fase 2d — Gera relatório markdown único para revisão dos 42 acórdãos.

Lê data/acordaos_relevantes.csv (output da fase 2c) e produz um arquivo
markdown legível, agrupado por processo, com:
  - SUMARIO/ASSUNTO completos
  - Camada (ouro/prata/carteira/corpo/contexto)
  - Contagem de menções FI-FGTS no VOTO/RELATORIO
  - Marcação [APROVADO] nos 12 já validados
  - Link de pesquisa no TCU

Saída: data/revisao_fase2c.md
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fase1_explora import DATA_DIR  # noqa: E402

APROVADOS = {
    ("210", "2008"), ("2415", "2012"), ("2526", "2012"),
    ("1052", "2014"), ("3511", "2014"), ("1329", "2016"),
    ("370", "2016"), ("870", "2016"), ("2757", "2018"),
    ("1232", "2019"), ("3016", "2020"), ("3150", "2021"),
}

RX_CORPO_FIFGTS = re.compile(
    r"FI[\s\-/]?FGTS|Fundo\s+de\s+Investimento\s+do\s+(FGTS|Fundo\s+de\s+Garantia)",
    re.IGNORECASE,
)

ICONES = {
    "ouro": "🏆 OURO",
    "prata": "🥈 PRATA",
    "carteira": "🏘️ CARTEIRA",
    "corpo": "📖 CORPO",
    "contexto": "📎 CONTEXTO",
}


def link_tcu(num: str, ano: str) -> str:
    """URL de busca no portal TCU Jurisprudência."""
    q = f"NUMACORDAO%3A{num}%20ANOACORDAO%3A{ano}"
    return (f"https://pesquisa.apps.tcu.gov.br/documento/acordao-completo/"
            f"*/{q}/DTRELEVANCIA%20desc/0/")


def clean(s: object) -> str:
    if s is None:
        return ""
    s = str(s).strip()
    if s.lower() == "nan":
        return ""
    return s


def main() -> int:
    df = pd.read_csv(
        DATA_DIR / "acordaos_relevantes.csv",
        dtype=str,
        encoding="utf-8-sig",
    )

    # Parse data para ordenação
    df["_DT"] = pd.to_datetime(df["DATASESSAO"], errors="coerce", dayfirst=True)

    # Contagem de FI-FGTS no corpo
    def count_corpo(row: pd.Series) -> int:
        voto = clean(row.get("VOTO"))
        rel = clean(row.get("RELATORIO"))
        return len(RX_CORPO_FIFGTS.findall(voto)) + len(RX_CORPO_FIFGTS.findall(rel))

    df["_n_corpo"] = df.apply(count_corpo, axis=1)

    # Data mais antiga por processo, para ordenar
    dt_proc = df.groupby("PROC_NORM")["_DT"].min().to_dict()
    df["_DT_PROC"] = df["PROC_NORM"].map(dt_proc)

    df = df.sort_values(["_DT_PROC", "PROC_NORM", "_DT"]).reset_index(drop=True)

    # Estatísticas
    total = len(df)
    n_aprov = 0
    n_novos = 0
    n_sigiloso = 0
    por_camada: dict[str, int] = {}
    for _, r in df.iterrows():
        camada = clean(r.get("_camada")) or "?"
        por_camada[camada] = por_camada.get(camada, 0) + 1
        key = (clean(r.get("NUMACORDAO")), clean(r.get("ANOACORDAO")))
        if key in APROVADOS:
            n_aprov += 1
        else:
            n_novos += 1
        if "sigiloso" in clean(r.get("SUMARIO")).lower()[:80]:
            n_sigiloso += 1

    # Monta markdown
    linhas: list[str] = []
    linhas.append("# Revisão Fase 2c — Acórdãos Candidatos FI-FGTS / Carteiras FGTS\n")
    linhas.append(f"**Total:** {total} acórdãos em "
                  f"{df['PROC_NORM'].nunique()} processos TC\n")
    linhas.append(f"- Já aprovados antes: **{n_aprov}**")
    linhas.append(f"- Novos para decisão: **{n_novos}**")
    linhas.append(f"- Sigilosos (sumário oculto): **{n_sigiloso}**\n")

    linhas.append("**Camadas:**")
    for c in ["ouro", "prata", "carteira", "corpo", "contexto"]:
        if c in por_camada:
            linhas.append(f"- {ICONES[c]}: {por_camada[c]}")
    linhas.append("")
    linhas.append("**Legenda de decisão:** marque cada processo com ✅ (entra), "
                  "❌ (não entra) ou 🤔 (dúvida) no início da linha do título.\n")
    linhas.append("---\n")

    # Por processo
    for proc_norm, g in df.groupby("PROC_NORM", sort=False):
        g = g.sort_values("_DT")
        proc = clean(g["PROC"].iloc[0]) or "?"
        entidade = clean(g["ENTIDADE"].iloc[0])
        tipo = clean(g["TIPOPROCESSO"].iloc[0])
        assunto = clean(g["ASSUNTO"].iloc[0])

        tem_aprovado = any(
            (clean(r["NUMACORDAO"]), clean(r["ANOACORDAO"])) in APROVADOS
            for _, r in g.iterrows()
        )
        marcador = " [JÁ VALIDADO]" if tem_aprovado else ""

        linhas.append(f"## Processo {proc}{marcador}")
        linhas.append(f"**Tipo:** {tipo}  ")
        linhas.append(f"**Entidade:** {entidade[:300]}  ")
        if assunto:
            linhas.append(f"**Assunto do processo:** {assunto[:500]}  ")
        linhas.append(f"**Acórdãos no processo:** {len(g)}\n")

        for _, r in g.iterrows():
            num = clean(r.get("NUMACORDAO"))
            ano = clean(r.get("ANOACORDAO"))
            col = clean(r.get("COLEGIADO"))
            rel = clean(r.get("RELATOR"))
            dt = clean(r.get("DATASESSAO"))
            camada = clean(r.get("_camada")) or "?"
            n_corpo = int(r.get("_n_corpo", 0) or 0)
            sumario = clean(r.get("SUMARIO"))

            aprov = (num, ano) in APROVADOS
            tag = "✓ " if aprov else ""
            icone = ICONES.get(camada, camada)

            linhas.append(f"### {tag}Ac {num}/{ano} — {col} — {dt}")
            linhas.append(f"*Relator:* {rel}  ")
            linhas.append(f"*Camada:* {icone}  | *Menções FI-FGTS no corpo:* "
                          f"{n_corpo}  ")
            linhas.append(f"*Link:* <{link_tcu(num, ano)}>\n")
            if sumario:
                linhas.append(f"> {sumario}\n")
            else:
                linhas.append("> *(sem sumário)*\n")

        linhas.append("---\n")

    saida = DATA_DIR / "revisao_fase2c.md"
    saida.write_text("\n".join(linhas), encoding="utf-8")

    print(f"[ok] {total} acórdãos agrupados em {df['PROC_NORM'].nunique()} "
          f"processos")
    print(f"[ok] {n_aprov} já aprovados | {n_novos} novos | "
          f"{n_sigiloso} sigilosos")
    print(f"[ok] salvo em {saida}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
