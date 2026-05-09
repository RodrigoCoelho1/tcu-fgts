"""Migra dados do schema antigo (tcu.db) para o novo schema unificado (acervo.db).

Schema novo `documentos`:
  - id          INTEGER PRIMARY KEY
  - fonte       TEXT     ('TCU' | 'CGU')
  - tipo        TEXT     (Acordao | Sumula | Auditoria | Relatorio | ...)
  - num         TEXT     (numero do documento)
  - ano         TEXT
  - orgao       TEXT     (colegiado/relator TCU; unidade auditora CGU)
  - data        TEXT     (data ISO YYYY-MM-DD se possivel)
  - titulo      TEXT
  - sumario     TEXT
  - texto_completo TEXT
  - escopo      TEXT     ('fi-fgts' | 'carteira-fgts' | 'ambos')
  - url_origem  TEXT
  - sigiloso    INTEGER  (0/1)

Tabela FTS5 `documentos_fts` indexa titulo + texto_completo.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "tcu.db"
DST = ROOT / "data" / "acervo.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS documentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fonte TEXT NOT NULL,
    tipo TEXT,
    num TEXT,
    ano TEXT,
    orgao TEXT,
    data TEXT,
    titulo TEXT,
    sumario TEXT,
    texto_completo TEXT,
    escopo TEXT,
    url_origem TEXT,
    sigiloso INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_doc_fonte ON documentos(fonte);
CREATE INDEX IF NOT EXISTS idx_doc_ano ON documentos(ano);
CREATE INDEX IF NOT EXISTS idx_doc_tipo ON documentos(tipo);
CREATE INDEX IF NOT EXISTS idx_doc_escopo ON documentos(escopo);

CREATE VIRTUAL TABLE IF NOT EXISTS documentos_fts USING fts5(
    titulo, texto_completo,
    content='documentos', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS documentos_ai AFTER INSERT ON documentos BEGIN
    INSERT INTO documentos_fts(rowid, titulo, texto_completo)
    VALUES (new.id, new.titulo, new.texto_completo);
END;

CREATE TRIGGER IF NOT EXISTS documentos_ad AFTER DELETE ON documentos BEGIN
    INSERT INTO documentos_fts(documentos_fts, rowid, titulo, texto_completo)
    VALUES ('delete', old.id, old.titulo, old.texto_completo);
END;

CREATE TRIGGER IF NOT EXISTS documentos_au AFTER UPDATE ON documentos BEGIN
    INSERT INTO documentos_fts(documentos_fts, rowid, titulo, texto_completo)
    VALUES ('delete', old.id, old.titulo, old.texto_completo);
    INSERT INTO documentos_fts(rowid, titulo, texto_completo)
    VALUES (new.id, new.titulo, new.texto_completo);
END;
"""


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def normaliza_escopo(escopo_csv: str | None) -> str:
    if not escopo_csv:
        return ""
    parts = {p.strip() for p in escopo_csv.split(",") if p.strip()}
    has_fi = "fi_fgts" in parts
    has_ca = "carteira_fgts" in parts
    if has_fi and has_ca:
        return "ambos"
    if has_fi:
        return "fi-fgts"
    if has_ca:
        return "carteira-fgts"
    return ""


def migrar_tcu(src: sqlite3.Connection, dst: sqlite3.Connection) -> int:
    src.row_factory = sqlite3.Row
    rows = src.execute("SELECT * FROM acordaos").fetchall()
    n = 0
    for r in rows:
        titulo = f"Acórdão TCU {r['num_acordao']}/{r['ano_acordao']} — {r['colegiado'] or ''}"
        texto = "\n\n".join(filter(None, [
            r["sumario"] or "",
            r["acordao_txt"] or "",
            r["relatorio_txt"] or "",
            r["voto_txt"] or "",
        ]))
        orgao = " · ".join(filter(None, [r["colegiado"], r["relator"]]))
        dst.execute(
            """INSERT INTO documentos
               (fonte, tipo, num, ano, orgao, data, titulo, sumario,
                texto_completo, escopo, url_origem, sigiloso)
               VALUES ('TCU', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                r["tipo_processo"] or "Acórdão",
                r["num_acordao"],
                r["ano_acordao"],
                orgao,
                r["data_sessao"],
                titulo,
                r["sumario"],
                texto,
                normaliza_escopo(r["escopo"]),
                r["url_tcu"],
                int(r["sigiloso"] or 0),
            ),
        )
        n += 1
    dst.commit()
    return n


def main() -> None:
    if DST.exists():
        DST.unlink()
    print(f"Criando {DST}…")
    dst = sqlite3.connect(DST)
    init_schema(dst)

    if not SRC.exists():
        print(f"⚠️  {SRC} não encontrado — DB vazio criado.")
        return

    src = sqlite3.connect(SRC)
    n = migrar_tcu(src, dst)
    print(f"✅ Migrados {n} acórdãos TCU.")

    # Sanity FTS check
    cnt = dst.execute("SELECT COUNT(*) FROM documentos_fts").fetchone()[0]
    print(f"   FTS5 indexou {cnt} documentos.")
    src.close()
    dst.close()


if __name__ == "__main__":
    main()
