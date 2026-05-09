"""SQLite helpers para o acervo unificado TCU + CGU (FI-FGTS / Carteira FGTS)."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "acervo.db"

ESCOPOS = [
    ("fi-fgts", "FI-FGTS"),
    ("carteira-fgts", "Carteira Administrada do FGTS"),
    ("ambos", "FI-FGTS + Carteira FGTS"),
]

FONTES = [("TCU", "TCU"), ("CGU", "CGU")]


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


_FTS_SAFE = re.compile(r"[A-Za-z0-9À-ÿ]+")


def build_fts_query(q: str) -> str:
    """Converte texto livre em query MATCH segura para FTS5."""
    q = (q or "").strip()
    if not q:
        return ""
    frases: list[str] = []

    def _grab(m: re.Match[str]) -> str:
        frases.append(m.group(1))
        return " "

    resto = re.sub(r'"([^"]+)"', _grab, q)
    tokens = [t for t in _FTS_SAFE.findall(resto) if len(t) >= 2]
    partes = [f'"{p}"' for p in frases] + tokens
    return " AND ".join(partes)


def search_documentos(
    conn: sqlite3.Connection,
    q: str = "",
    ano: str = "",
    fonte: str = "",
    tipo: str = "",
    escopo: str = "",
    limit: int = 50,
) -> list[sqlite3.Row]:
    params: list[Any] = []
    where: list[str] = ["1=1"]
    join_fts = ""
    snippet_col = "'' AS snippet"
    order = "d.ano DESC, d.id DESC"

    fts = build_fts_query(q)
    if fts:
        join_fts = "JOIN documentos_fts f ON f.rowid = d.id"
        where.append("documentos_fts MATCH ?")
        params.append(fts)
        snippet_col = (
            "snippet(documentos_fts, -1, '<mark>', '</mark>', '…', 25) AS snippet"
        )
        order = "rank"

    if ano:
        where.append("d.ano = ?")
        params.append(ano)
    if fonte:
        where.append("d.fonte = ?")
        params.append(fonte)
    if tipo:
        where.append("d.tipo = ?")
        params.append(tipo)
    if escopo:
        where.append("d.escopo = ?")
        params.append(escopo)

    sql = f"""
        SELECT d.*, {snippet_col}
        FROM documentos d
        {join_fts}
        WHERE {' AND '.join(where)}
        ORDER BY {order}
        LIMIT {int(limit)}
    """
    return conn.execute(sql, params).fetchall()


def get_documento(conn: sqlite3.Connection, doc_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM documentos WHERE id = ?", (int(doc_id),)
    ).fetchone()


def get_documentos_by_ids(
    conn: sqlite3.Connection, ids: list[int]
) -> list[sqlite3.Row]:
    if not ids:
        return []
    placeholders = ",".join("?" * len(ids))
    return conn.execute(
        f"SELECT * FROM documentos WHERE id IN ({placeholders})", ids
    ).fetchall()


def facets(conn: sqlite3.Connection) -> dict[str, list]:
    def _col(sql: str) -> list[str]:
        return [r[0] for r in conn.execute(sql).fetchall() if r[0]]
    return {
        "anos": _col("SELECT DISTINCT ano FROM documentos ORDER BY ano DESC"),
        "tipos": _col("SELECT DISTINCT tipo FROM documentos WHERE tipo IS NOT NULL ORDER BY tipo"),
        "fontes": FONTES,
        "escopos": ESCOPOS,
    }


def stats(conn: sqlite3.Connection) -> dict[str, int]:
    def one(sql: str) -> int:
        return conn.execute(sql).fetchone()[0]
    return {
        "n_documentos": one("SELECT COUNT(*) FROM documentos"),
        "n_tcu": one("SELECT COUNT(*) FROM documentos WHERE fonte='TCU'"),
        "n_cgu": one("SELECT COUNT(*) FROM documentos WHERE fonte='CGU'"),
        "n_sigilosos": one("SELECT COUNT(*) FROM documentos WHERE sigiloso=1"),
    }
