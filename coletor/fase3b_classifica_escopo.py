"""
Fase 3b — Classifica cada processo por escopo:
    fi_fgts          : decisão sobre o Fundo de Investimento do FGTS
    carteira_fgts    : decisão sobre Carteiras Administradas do FGTS
                       (aplicação de recursos do FGTS em habitação,
                        saneamento e infraestrutura via Caixa)

Um mesmo processo pode ter os dois escopos (armazenado como CSV).
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fase1_explora import DATA_DIR  # noqa: E402

DB_PATH = DATA_DIR / "tcu.db"

# Classificação manual, baseada em revisão do conteúdo de cada processo
MAPEAMENTO = {
    # proc_norm: "escopo,escopo,..."
    "0109982007-6": "fi_fgts",                  # Ac 210/2008 PAC
    "0107932009-5": "carteira_fgts",            # Saneamento CAIXA/CCFGTS
    "0309092011-2": "fi_fgts",                  # Auditoria FI-FGTS
    "0237012012-9": "fi_fgts",                  # SOLI FI-FGTS
    "0333982011-9": "fi_fgts",                  # PC FI-FGTS
    "0328142013-5": "fi_fgts",                  # SCN Grupo EBX
    "0096492012-3": "fi_fgts",                  # FI-FGTS Paranapanema
    "0059352014-8": "fi_fgts",                  # Auditoria FI-FGTS Senado
    "0335742013-8": "fi_fgts",                  # PC FI-FGTS
    "0376292011-5": "carteira_fgts",            # Habitação/mercado capitais FGTS
    "0147772015-0": "fi_fgts",                  # SCN FI-FGTS/BNDES
    "0285412015-4": "fi_fgts,carteira_fgts",    # SOLI FGTS+FI-FGTS PC 2014
    "0315052015-5": "carteira_fgts",            # SCN BACEN/Caixa/FGTS TR
    "0169382015-1": "fi_fgts",                  # MON FI-FGTS
    "0123722014-5": "fi_fgts",                  # REPR FI-FGTS
    "0364992016-1": "fi_fgts",                  # MON FI-FGTS
    "0385132018-8": "fi_fgts",                  # CAIXA Sépsis
    "0352442017-8": "fi_fgts",                  # CAIXA PF/MPF
    "0339722018-4": "fi_fgts",                  # FI-FGTS 2011-2017
    "0010002019-5": "fi_fgts",                  # PC FI-FGTS 2016
    "0013362016-9": "fi_fgts",                  # PC FI-FGTS conflito
    "0311132019-2": "fi_fgts",                  # MON Ac 1232/2019
    "0165922017-4": "carteira_fgts",            # Auditoria Carteira Administrada
    "0311182019-4": "fi_fgts",                  # REPR FI-FGTS
    "0149202023-9": "fi_fgts",                  # MON LLX Açu
    "0071652022-6": "fi_fgts",                  # Yosemite FI-FGTS
    # Novos processos — FII Porto Maravilha / Gasômetro (carteiras administradas FGTS)
    # 01268820185 excluído (FISCOBRAS 2018 ETE Bauru — falso positivo)
    "00767220128": "carteira_fgts",             # REPR 2013 — Porto Maravilha irregularidades (Município RJ)
    "02169620195": "carteira_fgts",             # REPR 2019 — FII Porto Maravilha (CEF)
    "02222920248": "carteira_fgts",             # REPR 2024 — Desapropriação Terreno Gasômetro (FGTS)
    "03357920199": "carteira_fgts",             # Auditoria 2023 — Porto Maravilha (CEF/FGTS)
    # 03960020203 e 04043120193 caíram (1 menção no corpo — sinal insuficiente)
}


def main() -> int:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    # Normaliza chaves (remove hífens que aparecem no mapeamento manual)
    mapeamento = {k.replace("-", ""): v for k, v in MAPEAMENTO.items()}

    # Validação: todos os processos da base precisam estar mapeados
    procs_db = {r[0] for r in cur.execute("SELECT proc_norm FROM processos")}
    faltando = procs_db - set(mapeamento)
    sobrando = set(mapeamento) - procs_db
    if faltando:
        print(f"[erro] Processos sem mapeamento: {faltando}", file=sys.stderr)
        return 1
    if sobrando:
        print(f"[aviso] Mapeamento extra (não existe no DB): {sobrando}")

    for proc_norm, escopo in mapeamento.items():
        cur.execute(
            "UPDATE processos SET escopo = ? WHERE proc_norm = ?",
            (escopo, proc_norm),
        )
        cur.execute(
            "UPDATE acordaos SET escopo = ? WHERE proc_norm = ?",
            (escopo, proc_norm),
        )

    conn.commit()

    # Relatório
    print("Distribuição de processos por escopo:")
    for r in cur.execute("""
        SELECT escopo, COUNT(*), GROUP_CONCAT(proc_original, '; ')
        FROM processos GROUP BY escopo ORDER BY 2 DESC
    """):
        print(f"  {r[0]:<25} {r[1]:>3}")

    print("\nDistribuição de acórdãos por escopo:")
    for r in cur.execute("""
        SELECT escopo, COUNT(*) FROM acordaos GROUP BY escopo ORDER BY 2 DESC
    """):
        print(f"  {r[0]:<25} {r[1]:>3}")

    conn.close()
    print(f"\n[ok] escopos atualizados em {DB_PATH.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
