"""Thin SQLite helpers para o site."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "tcu.db"

# Ativos conhecidos (empresas/projetos investidos pelo FI-FGTS ou por Carteiras
# Administradas do FGTS) que têm ocorrência no corpus — exibidos como filtro.
KNOWN_ATIVOS: list[tuple[str, str]] = [
    # (label, termo de busca) — empresas/projetos investidos pelo FI-FGTS
    # ou pelas Carteiras Administradas do FGTS, com ocorrência confirmada
    # no corpus. Lista curada a partir de Wikipedia/CAIXA/BNDES/Novonor +
    # varredura por hits no DB.
    ("Alupar Investimento", "Alupar"),
    ("Brado Logística", "Brado"),
    ("Eldorado Brasil", "Eldorado"),
    ("FII Desenvolvimento Imobiliário", "FII Desenvolvimento Imobiliário"),
    ("FII Porto Maravilha / Gasômetro", "Porto Maravilha"),
    ("Gasômetro (Terreno FGTS)", "Gasômetro"),
    ("Foz do Brasil / Odebrecht Ambiental", "Foz do Brasil"),
    ("Grupo EBX / LLX / OGX / OSX", "EBX"),
    ("Invepar", "Invepar"),
    ("Karagounis", "Karagounis"),
    ("LLX / Porto do Açu", "LLX"),
    ("Madeira Energia (Jirau)", "Madeira Energia"),
    ("MRS Logística", "MRS"),
    ("OAS", "OAS"),
    ("Odebrecht Transport (OTP)", "Odebrecht"),
    ("Paranapanema", "Paranapanema"),
    ("Santo Antônio Energia", "Santo Antônio"),
]

ESCOPOS = [
    ("fi_fgts", "FI-FGTS"),
    ("carteira_fgts", "Carteiras Administradas do FGTS"),
]


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


# FTS5 usa caracteres especiais como operadores; isolamos termos do usuário
# em frases quotadas para evitar syntax errors (ex: "FI-FGTS" tem `-` = NOT).
_FTS_SAFE = re.compile(r'[A-Za-z0-9À-ÿ]+')


def build_fts_query(q: str) -> str:
    """Converte query livre em FTS MATCH seguro.

    - Palavras >= 3 chars viram termos AND
    - Frases entre aspas são preservadas
    - Remove tudo que possa quebrar o parser
    """
    q = q.strip()
    if not q:
        return ""

    # Extrai frases entre aspas
    frases: list[str] = []
    def _grab(m: re.Match[str]) -> str:
        frases.append(m.group(1))
        return " "
    resto = re.sub(r'"([^"]+)"', _grab, q)

    tokens = _FTS_SAFE.findall(resto)
    tokens = [t for t in tokens if len(t) >= 2]

    partes = [f'"{p}"' for p in frases] + tokens
    return " AND ".join(partes)


def search_acordaos(
    conn: sqlite3.Connection,
    q: str = "",
    ano: str = "",
    colegiado: str = "",
    relator: str = "",
    tipo: str = "",
    escopo: str = "",
    ativo: str = "",
    limit: int = 100,
) -> list[sqlite3.Row]:
    """Busca acórdãos combinando FTS + filtros. Retorna rows com snippet."""
    params: list[Any] = []
    where: list[str] = ["1=1"]
    join_fts = ""
    snippet_col = "'' AS snippet"
    order = "a.data_sessao DESC"

    # Ativo injeta frase na query FTS (aspas => virá como phrase)
    q_efetivo = q
    if ativo:
        q_efetivo = f'{q} "{ativo}"'.strip()

    fts = build_fts_query(q_efetivo)
    if fts:
        join_fts = "JOIN acordaos_fts f ON f.rowid = a.rowid"
        where.append("acordaos_fts MATCH ?")
        params.append(fts)
        snippet_col = (
            "snippet(acordaos_fts, -1, '<mark>', '</mark>', '…', 20) AS snippet"
        )
        order = "rank"

    if escopo:
        # escopo é CSV ("fi_fgts,carteira_fgts"), usar LIKE
        where.append("(',' || a.escopo || ',') LIKE ?")
        params.append(f"%,{escopo},%")
    if ano:
        where.append("a.ano_acordao = ?")
        params.append(ano)
    if colegiado:
        where.append("a.colegiado = ?")
        params.append(colegiado)
    if relator:
        where.append("a.relator LIKE ?")
        params.append(f"%{relator}%")
    if tipo:
        where.append("a.tipo_processo = ?")
        params.append(tipo)

    sql = f"""
        SELECT a.*, {snippet_col}
        FROM acordaos a
        {join_fts}
        WHERE {' AND '.join(where)}
        ORDER BY {order}
        LIMIT {int(limit)}
    """
    return conn.execute(sql, params).fetchall()


def list_processos(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("""
        SELECT p.*, COUNT(a.key) AS n
        FROM processos p
        LEFT JOIN acordaos a ON a.proc_norm = p.proc_norm
        GROUP BY p.proc_norm
        ORDER BY p.primeira_data DESC
    """).fetchall()


def get_processo(conn: sqlite3.Connection, proc_norm: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM processos WHERE proc_norm = ?", (proc_norm,)
    ).fetchone()


def get_acordaos_do_processo(
    conn: sqlite3.Connection, proc_norm: str
) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT * FROM acordaos
           WHERE proc_norm = ?
           ORDER BY data_sessao""",
        (proc_norm,),
    ).fetchall()


def get_acordao(conn: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM acordaos WHERE key = ?", (key,)
    ).fetchone()


def facets(conn: sqlite3.Connection) -> dict[str, list[str]]:
    def _col(sql: str) -> list[str]:
        return [r[0] for r in conn.execute(sql).fetchall() if r[0]]
    return {
        "anos": _col(
            "SELECT DISTINCT ano_acordao FROM acordaos ORDER BY ano_acordao DESC"
        ),
        "colegiados": _col(
            "SELECT DISTINCT colegiado FROM acordaos ORDER BY colegiado"
        ),
        "tipos": _col(
            "SELECT DISTINCT tipo_processo FROM acordaos ORDER BY tipo_processo"
        ),
        "escopos": ESCOPOS,
        "ativos": KNOWN_ATIVOS,
    }


def stats(conn: sqlite3.Connection) -> dict[str, int]:
    def one(sql: str) -> int:
        return conn.execute(sql).fetchone()[0]
    return {
        "n_processos": one("SELECT COUNT(*) FROM processos"),
        "n_acordaos": one("SELECT COUNT(*) FROM acordaos"),
        "n_sigilosos": one("SELECT COUNT(*) FROM acordaos WHERE sigiloso=1"),
    }
