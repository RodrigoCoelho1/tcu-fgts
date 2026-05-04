"""
Fase 3 — Base SQLite + FTS5 dos acórdãos curados.

Lê data/acordaos_definitivos.csv e popula data/tcu.db com:
  - tabela `processos`     (agregado por PROC TC)
  - tabela `acordaos`      (uma linha por acórdão)
  - tabela virtual `acordaos_fts`  (FTS5 sobre sumário+assunto+corpo)

O schema foi pensado para futuro escalonamento: a coluna `escopo` permite
filtrar por `fi_fgts`, `carteira_fgts`, `caixa_geral`, etc. sem refactor.

Uso:
    uv run python coletor/fase3_sqlite.py

Idempotente: apaga e recria tcu.db a cada execução.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fase1_explora import DATA_DIR  # noqa: E402

DB_PATH = DATA_DIR / "tcu.db"
CSV_PATH = DATA_DIR / "acordaos_definitivos.csv"


# ------------------------------ schema -------------------------------------- #

SCHEMA = """
PRAGMA foreign_keys = ON;

DROP TABLE IF EXISTS acordaos_fts;
DROP TABLE IF EXISTS acordaos;
DROP TABLE IF EXISTS processos;

CREATE TABLE processos (
    proc_norm          TEXT PRIMARY KEY,
    proc_original      TEXT NOT NULL,
    tipo               TEXT,
    entidade           TEXT,
    assunto            TEXT,
    primeira_data      TEXT,           -- ISO YYYY-MM-DD
    ultima_data        TEXT,
    n_acordaos         INTEGER NOT NULL,
    escopo             TEXT NOT NULL DEFAULT 'fi_fgts',
    sigiloso           INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX idx_proc_escopo ON processos(escopo);
CREATE INDEX idx_proc_data   ON processos(primeira_data);

CREATE TABLE acordaos (
    key                TEXT PRIMARY KEY,   -- ex: ACORDAO-COMPLETO-2439610
    num_acordao        TEXT NOT NULL,
    ano_acordao        TEXT NOT NULL,
    data_sessao        TEXT,               -- ISO YYYY-MM-DD
    colegiado          TEXT,
    relator            TEXT,
    tipo_processo      TEXT,
    proc_original      TEXT,
    proc_norm          TEXT NOT NULL REFERENCES processos(proc_norm),

    entidade           TEXT,
    assunto            TEXT,
    sumario            TEXT,
    acordao_txt        TEXT,
    relatorio_txt      TEXT,
    voto_txt           TEXT,

    camada             TEXT,               -- ouro/prata/carteira/corpo/contexto
    escopo             TEXT NOT NULL DEFAULT 'fi_fgts',
    n_mencoes_fifgts   INTEGER DEFAULT 0,
    sigiloso           INTEGER NOT NULL DEFAULT 0,
    url_tcu            TEXT
);

CREATE INDEX idx_ac_proc      ON acordaos(proc_norm);
CREATE INDEX idx_ac_data      ON acordaos(data_sessao);
CREATE INDEX idx_ac_camada    ON acordaos(camada);
CREATE INDEX idx_ac_escopo    ON acordaos(escopo);
CREATE INDEX idx_ac_relator   ON acordaos(relator);

-- FTS5 sobre os campos textuais longos (com unicode61 + remover diacríticos)
CREATE VIRTUAL TABLE acordaos_fts USING fts5(
    sumario,
    assunto,
    acordao_txt,
    relatorio_txt,
    voto_txt,
    content='acordaos',
    content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER acordaos_ai AFTER INSERT ON acordaos BEGIN
    INSERT INTO acordaos_fts(rowid, sumario, assunto, acordao_txt,
                             relatorio_txt, voto_txt)
    VALUES (new.rowid, new.sumario, new.assunto, new.acordao_txt,
            new.relatorio_txt, new.voto_txt);
END;

CREATE TRIGGER acordaos_ad AFTER DELETE ON acordaos BEGIN
    INSERT INTO acordaos_fts(acordaos_fts, rowid, sumario, assunto,
                             acordao_txt, relatorio_txt, voto_txt)
    VALUES('delete', old.rowid, old.sumario, old.assunto, old.acordao_txt,
           old.relatorio_txt, old.voto_txt);
END;

CREATE TRIGGER acordaos_au AFTER UPDATE ON acordaos BEGIN
    INSERT INTO acordaos_fts(acordaos_fts, rowid, sumario, assunto,
                             acordao_txt, relatorio_txt, voto_txt)
    VALUES('delete', old.rowid, old.sumario, old.assunto, old.acordao_txt,
           old.relatorio_txt, old.voto_txt);
    INSERT INTO acordaos_fts(rowid, sumario, assunto, acordao_txt,
                             relatorio_txt, voto_txt)
    VALUES (new.rowid, new.sumario, new.assunto, new.acordao_txt,
            new.relatorio_txt, new.voto_txt);
END;
"""


# ------------------------------ helpers ------------------------------------- #

def clean(s: object) -> str:
    if s is None:
        return ""
    s = str(s).strip()
    if s.lower() in ("", "nan", "none"):
        return ""
    return s


def iso_data(dt_br: str) -> str:
    """Converte 'dd/mm/yyyy' → 'yyyy-mm-dd'. Retorna '' se inválido."""
    dt_br = clean(dt_br)
    if not dt_br:
        return ""
    try:
        return pd.to_datetime(dt_br, dayfirst=True).strftime("%Y-%m-%d")
    except Exception:
        return ""


def url_tcu(num: str, ano: str) -> str:
    return (f"https://pesquisa.apps.tcu.gov.br/documento/acordao-completo/"
            f"*/NUMACORDAO%3A{num}%20ANOACORDAO%3A{ano}/"
            f"DTRELEVANCIA%20desc/0/")


def is_sigiloso(sumario: str) -> bool:
    return "sigiloso" in sumario.lower()[:80]


# ------------------------------ ingest -------------------------------------- #

def build_processos(df: pd.DataFrame) -> pd.DataFrame:
    # Primeiro acórdão por data (para nome/tipo canônicos)
    df = df.copy()
    df["_DT"] = pd.to_datetime(df["DATASESSAO"], errors="coerce", dayfirst=True)
    df = df.sort_values("_DT")

    grupos = []
    for proc_norm, g in df.groupby("PROC_NORM", sort=False):
        first = g.iloc[0]
        all_sigiloso = all(
            is_sigiloso(clean(r.get("SUMARIO"))) for _, r in g.iterrows()
        )
        grupos.append({
            "proc_norm": proc_norm,
            "proc_original": clean(first.get("PROC")),
            "tipo": clean(first.get("TIPOPROCESSO")),
            "entidade": clean(first.get("ENTIDADE"))[:500],
            "assunto": clean(first.get("ASSUNTO"))[:1000],
            "primeira_data": iso_data(first.get("DATASESSAO", "")),
            "ultima_data": iso_data(g.iloc[-1].get("DATASESSAO", "")),
            "n_acordaos": len(g),
            "escopo": "fi_fgts",  # default; pode ser refinado por proc
            "sigiloso": 1 if all_sigiloso else 0,
        })
    return pd.DataFrame(grupos)


def build_acordaos(df: pd.DataFrame) -> list[dict]:
    import re
    rx_ff = re.compile(
        r"FI[\s\-/]?FGTS|Fundo\s+de\s+Investimento\s+do\s+(FGTS|Fundo\s+de\s+Garantia)",
        re.IGNORECASE,
    )
    rows = []
    for _, r in df.iterrows():
        voto = clean(r.get("VOTO"))
        rel = clean(r.get("RELATORIO"))
        n_mencoes = len(rx_ff.findall(voto)) + len(rx_ff.findall(rel))
        sumario = clean(r.get("SUMARIO"))
        num = clean(r.get("NUMACORDAO"))
        ano = clean(r.get("ANOACORDAO"))

        rows.append({
            "key": clean(r.get("KEY")),
            "num_acordao": num,
            "ano_acordao": ano,
            "data_sessao": iso_data(r.get("DATASESSAO", "")),
            "colegiado": clean(r.get("COLEGIADO")),
            "relator": clean(r.get("RELATOR")),
            "tipo_processo": clean(r.get("TIPOPROCESSO")),
            "proc_original": clean(r.get("PROC")),
            "proc_norm": clean(r.get("PROC_NORM")),
            "entidade": clean(r.get("ENTIDADE"))[:500],
            "assunto": clean(r.get("ASSUNTO")),
            "sumario": sumario,
            "acordao_txt": clean(r.get("ACORDAO")),
            "relatorio_txt": rel,
            "voto_txt": voto,
            "camada": clean(r.get("_camada")),
            "escopo": "fi_fgts",
            "n_mencoes_fifgts": n_mencoes,
            "sigiloso": 1 if is_sigiloso(sumario) else 0,
            "url_tcu": url_tcu(num, ano),
        })
    return rows


def main() -> int:
    print(f"[info] Lendo {CSV_PATH.name}")
    df = pd.read_csv(CSV_PATH, dtype=str, encoding="utf-8-sig")
    print(f"[info] {len(df)} acórdãos a ingerir")

    if DB_PATH.exists():
        DB_PATH.unlink()
        print(f"[info] {DB_PATH.name} anterior removido")

    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    print("[ok] schema criado")

    # Processos
    procs = build_processos(df)
    procs.to_sql("processos", conn, if_exists="append", index=False)
    print(f"[ok] {len(procs)} processos inseridos")

    # Acórdãos (um a um, pra disparar os triggers do FTS)
    acs = build_acordaos(df)
    cols = list(acs[0].keys())
    placeholders = ",".join(f":{c}" for c in cols)
    conn.executemany(
        f"INSERT INTO acordaos ({','.join(cols)}) VALUES ({placeholders})",
        acs,
    )
    conn.commit()
    print(f"[ok] {len(acs)} acórdãos inseridos (FTS populado)")

    # Estatísticas
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM acordaos_fts")
    print(f"[ok] FTS rows: {cur.fetchone()[0]}")

    cur.execute("""
        SELECT camada, COUNT(*), SUM(LENGTH(acordao_txt || relatorio_txt || voto_txt))
        FROM acordaos GROUP BY camada ORDER BY 2 DESC
    """)
    print("\nPor camada:")
    for camada, n, tamanho in cur.fetchall():
        mb = (tamanho or 0) / (1024 * 1024)
        print(f"  {camada:<10} {n:>3} acórdãos  ({mb:.2f} MB de texto)")

    # Smoke test do FTS
    print("\n[smoke test] busca FTS por 'carteira administrada':")
    cur.execute("""
        SELECT a.num_acordao, a.ano_acordao, SUBSTR(a.sumario, 1, 80)
        FROM acordaos a
        JOIN acordaos_fts f ON f.rowid = a.rowid
        WHERE acordaos_fts MATCH 'carteira NEAR administrada'
        LIMIT 5
    """)
    for num, ano, sum_ in cur.fetchall():
        print(f"  Ac {num}/{ano}: {sum_}")

    print("\n[smoke test] busca FTS por 'saneamento habitacao infraestrutura':")
    cur.execute("""
        SELECT a.num_acordao, a.ano_acordao, SUBSTR(a.sumario, 1, 80)
        FROM acordaos a
        JOIN acordaos_fts f ON f.rowid = a.rowid
        WHERE acordaos_fts MATCH 'saneamento AND habitacao'
        LIMIT 5
    """)
    for num, ano, sum_ in cur.fetchall():
        print(f"  Ac {num}/{ano}: {sum_}")

    conn.close()
    print(f"\n[ok] base salva em {DB_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
