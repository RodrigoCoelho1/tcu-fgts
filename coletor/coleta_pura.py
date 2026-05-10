"""
Coleta TOTAL TCU — regex puro, sem curadoria.

Pipeline único:
  1. Baixa índice mestre + todos os CSVs anuais de Acórdãos (configurável)
  2. Aplica REGEX PURO (PATTERNS abaixo) — qualquer match em qualquer campo textual
     classifica o documento como capturado.
  3. Re-cria a tabela `documentos` em `data/acervo.db` (TCU only — preserva CGU
     se houver) e popula com os hits + escopo (fi-fgts | carteira-fgts | ambos).
  4. Reconstrói FTS5.
  5. Sync Obsidian: para cada doc, escreve uma nota markdown em
     03_Resources/caixa/tcu-cgu/tcu/.

Uso:
    python coletor/coleta_pura.py --download   # baixa CSVs faltantes
    python coletor/coleta_pura.py --process    # processa o que está em data/raw
    python coletor/coleta_pura.py --sync       # apenas sync Obsidian (pula DB)
    python coletor/coleta_pura.py --all        # tudo
"""
from __future__ import annotations

import argparse
import io
import re
import sqlite3
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

import httpx
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW = DATA / "raw"
DB_PATH = DATA / "acervo.db"
OBSIDIAN_BASE = Path(r"G:\Meu Drive\03_Claude\Obsidian\03_Resources\caixa\tcu-cgu")
OBSIDIAN_TCU = OBSIDIAN_BASE / "tcu"

INDICE = ("https://sites.tcu.gov.br/dados-abertos/jurisprudencia/"
          "arquivos/jurisprudencia-arquivos.csv")

USER_AGENT = "tcu-fgts-coletor/2.0 (regex puro)"
HTTP_TIMEOUT = 600.0

ANO_INICIO = 2007  # FI-FGTS criado em 2007 — nada antes disso é relevante
ANO_FIM = None      # None = pega tudo até o ano atual

# Regex compostos — case-insensitive
PATTERNS = [
    re.compile(r"FI[\s\-/]?FGTS", re.IGNORECASE),
    re.compile(r"Fundo de Investimento.{0,30}FGTS", re.IGNORECASE | re.DOTALL),
    re.compile(r"Carteira[s]?\s+Administrada[s]?.{0,80}?(FGTS|Fundo de Garantia)",
               re.IGNORECASE | re.DOTALL),
    re.compile(r"CA[\s\-]?FGTS", re.IGNORECASE),
]

RX_FI = re.compile(r"FI[\s\-/]?FGTS|Fundo de Investimento.{0,30}FGTS",
                   re.IGNORECASE | re.DOTALL)
RX_CA = re.compile(r"Carteira[s]?\s+Administrada[s]?.{0,80}?(FGTS|Fundo de Garantia)|CA[\s\-]?FGTS",
                   re.IGNORECASE | re.DOTALL)

MAX_TEXTO_OBSIDIAN = 100_000  # 100 KB

# --- helpers ---

def slugify(s: str, max_len: int = 60) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^\w\s-]", "", s.lower())
    s = re.sub(r"[\s_]+", "-", s).strip("-")
    return s[:max_len].strip("-") or "sem-titulo"


def matches_any(texto: str) -> bool:
    if not texto:
        return False
    for p in PATTERNS:
        if p.search(texto):
            return True
    return False


def detectar_escopo(texto: str) -> str:
    has_fi = bool(RX_FI.search(texto))
    has_ca = bool(RX_CA.search(texto))
    if has_fi and has_ca:
        return "ambos"
    if has_fi:
        return "fi-fgts"
    if has_ca:
        return "carteira-fgts"
    return "fi-fgts"  # fallback: deve ter casado por outro pattern


# --- Fase 1: Download ---

def baixar_indice(client: httpx.Client) -> pd.DataFrame:
    print(f"[idx] {INDICE}")
    r = client.get(INDICE)
    r.raise_for_status()
    linhas = r.text.strip().split("\n")
    df = pd.read_csv(io.StringIO("\n".join(linhas[1:])))
    df.columns = [c.strip().upper() for c in df.columns]
    df["ANO"] = pd.to_numeric(df["ANO"], errors="coerce")
    return df


def baixar_arquivo(client: httpx.Client, url: str) -> Path:
    nome = url.rsplit("/", 1)[-1]
    dest = RAW / nome
    if dest.exists() and dest.stat().st_size > 1024:
        print(f"[cache] {nome} ({dest.stat().st_size//1024:,} KB)")
        return dest
    print(f"[down ] {nome}")
    t0 = time.time()
    with client.stream("GET", url) as r:
        r.raise_for_status()
        with dest.open("wb") as f:
            for chunk in r.iter_bytes(64 * 1024):
                f.write(chunk)
    dt = time.time() - t0
    print(f"[ok   ] {nome} ({dest.stat().st_size//1024:,} KB, {dt:.0f}s)")
    return dest


def fase_download(anos_extra: list[str] = None) -> list[Path]:
    RAW.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=HTTP_TIMEOUT,
                      headers={"User-Agent": USER_AGENT},
                      follow_redirects=True) as client:
        idx = baixar_indice(client)
        # Acordaos anuais
        alvo = idx[(idx["BASE"] == "Acórdãos") & (idx["ANO"] >= ANO_INICIO)].copy()
        if ANO_FIM:
            alvo = alvo[alvo["ANO"] <= ANO_FIM]
        alvo = alvo.sort_values("ANO")
        # Bases curadas adicionais
        bases_extra = {"Jurisprudência Selecionada", "Súmulas", "Respostas a Consultas",
                       "Boletim de Jurisprudência", "Boletim de Pessoal",
                       "Informativo de Licitações e Contratos"}
        extras = idx[idx["BASE"].isin(bases_extra)]
        print(f"[plan] {len(alvo)} CSVs anuais ({int(alvo['ANO'].min())}-{int(alvo['ANO'].max())}) "
              f"+ {len(extras)} bases curadas")
        paths = []
        for _, row in pd.concat([alvo, extras]).iterrows():
            try:
                p = baixar_arquivo(client, row["ARQUIVO"])
                paths.append(p)
            except Exception as e:
                print(f"[ERR ] {row['ARQUIVO']}: {e}", file=sys.stderr)
        return paths


# --- Fase 2: Processar com regex puro ---

def ler_csv_robusto(path: Path) -> pd.DataFrame | None:
    tentativas = [
        dict(encoding="utf-8-sig", sep="|", quotechar='"', engine="python"),
        dict(encoding="latin-1", sep="|", quotechar='"', engine="python"),
        dict(encoding="utf-8-sig", sep="|", quotechar='"', engine="python",
             on_bad_lines="skip"),
        dict(encoding="latin-1", sep="|", quotechar='"', engine="python",
             on_bad_lines="skip"),
    ]
    for kw in tentativas:
        try:
            df = pd.read_csv(path, dtype=str, **kw)
            if df.shape[1] >= 2:
                return df
        except Exception:
            continue
    print(f"[ERR ] não leu {path.name}", file=sys.stderr)
    return None


def extrair_doc(row: pd.Series, base_nome: str) -> dict | None:
    """Concatena todos os campos textuais e testa regex. Retorna dict pronto pra DB."""
    cols = [c for c in row.index if isinstance(row[c], str) or pd.notna(row[c])]
    textos = []
    for c in cols:
        v = row[c]
        if v is None or (isinstance(v, float) and pd.isna(v)):
            continue
        s = str(v).strip()
        if s and s.lower() != "nan":
            textos.append(s)
    full = "\n".join(textos)
    if not matches_any(full):
        return None

    num = str(row.get("NUMACORDAO") or row.get("NUMERO") or row.get("NUM") or "").strip()
    ano = str(row.get("ANOACORDAO") or row.get("ANO") or "").strip()
    if ano and "." in ano:
        ano = ano.split(".")[0]
    tipo = str(row.get("TIPOPROCESSO") or row.get("TIPO") or base_nome).strip()
    colegiado = str(row.get("COLEGIADO") or "").strip()
    relator = str(row.get("RELATOR") or row.get("AUTORTESE") or "").strip()
    orgao = " · ".join(x for x in [colegiado, relator] if x and x != "nan")
    data_sessao = str(row.get("DATASESSAO") or row.get("DATA") or "").strip()
    enunciado = str(row.get("ENUNCIADO") or row.get("SUMARIO") or "").strip()
    url = str(row.get("URL") or row.get("URLACORDAO") or "").strip()
    sigiloso = "SIGILOSO" in tipo.upper()

    # Título
    if num and ano:
        titulo = f"Acórdão TCU {num}/{ano}" + (f" — {colegiado}" if colegiado and colegiado != "nan" else "")
    else:
        titulo = f"{base_nome} — {(enunciado[:80] if enunciado else 'sem título')}"

    return {
        "fonte": "TCU",
        "tipo": tipo if tipo and tipo != "nan" else "Acórdão",
        "num": num if num and num != "nan" else None,
        "ano": ano if ano and ano != "nan" else None,
        "orgao": orgao or None,
        "data": data_sessao if data_sessao and data_sessao != "nan" else None,
        "titulo": titulo,
        "sumario": (enunciado[:2000] if enunciado and enunciado != "nan" else None),
        "texto_completo": full,
        "escopo": detectar_escopo(full),
        "url_origem": url if url and url != "nan" else None,
        "sigiloso": 1 if sigiloso else 0,
    }


def fase_processar() -> int:
    csvs = sorted(RAW.glob("*.csv"))
    print(f"[proc] {len(csvs)} CSVs em data/raw/")

    docs: list[dict] = []
    seen_keys: set[tuple] = set()
    for p in csvs:
        df = ler_csv_robusto(p)
        if df is None or df.empty:
            continue
        df.columns = [c.strip().upper() for c in df.columns]
        ano_arq = "?"
        m = re.search(r"(\d{4})", p.stem)
        if m:
            ano_arq = m.group(1)
        n_hits = 0
        for _, row in df.iterrows():
            d = extrair_doc(row, p.stem)
            if d is None:
                continue
            key = (d.get("num"), d.get("ano"), d["titulo"][:80])
            if key in seen_keys:
                continue
            seen_keys.add(key)
            docs.append(d)
            n_hits += 1
        print(f"  {p.name:<50} {len(df):>7,} linhas → {n_hits:>4} hits")

    print(f"[proc] TOTAL hits únicos: {len(docs)}")

    # Re-cria DB do zero (preserva CGU se houver)
    cgu_rows = []
    if DB_PATH.exists():
        c = sqlite3.connect(DB_PATH)
        try:
            cgu_rows = c.execute(
                "SELECT fonte,tipo,num,ano,orgao,data,titulo,sumario,texto_completo,"
                "escopo,url_origem,sigiloso FROM documentos WHERE fonte='CGU'"
            ).fetchall()
        except sqlite3.OperationalError:
            pass
        c.close()
    print(f"[db  ] preservando {len(cgu_rows)} docs CGU")

    # zera tabelas TCU
    conn = sqlite3.connect(DB_PATH)
    conn.executescript("""
        DROP TABLE IF EXISTS documentos_fts;
        DROP TABLE IF EXISTS documentos_fts_data;
        DROP TABLE IF EXISTS documentos_fts_idx;
        DROP TABLE IF EXISTS documentos_fts_docsize;
        DROP TABLE IF EXISTS documentos_fts_config;
        DROP TRIGGER IF EXISTS documentos_ai;
        DROP TRIGGER IF EXISTS documentos_ad;
        DROP TRIGGER IF EXISTS documentos_au;
        DROP TABLE IF EXISTS documentos;
        CREATE TABLE documentos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fonte TEXT NOT NULL,
            tipo TEXT, num TEXT, ano TEXT, orgao TEXT, data TEXT,
            titulo TEXT, sumario TEXT, texto_completo TEXT,
            escopo TEXT, url_origem TEXT, sigiloso INTEGER DEFAULT 0
        );
        CREATE INDEX idx_doc_fonte ON documentos(fonte);
        CREATE INDEX idx_doc_ano ON documentos(ano);
        CREATE INDEX idx_doc_escopo ON documentos(escopo);
        CREATE VIRTUAL TABLE documentos_fts USING fts5(
            titulo, texto_completo,
            content='documentos', content_rowid='id',
            tokenize='unicode61 remove_diacritics 2'
        );
    """)

    insert_sql = """INSERT INTO documentos
        (fonte,tipo,num,ano,orgao,data,titulo,sumario,texto_completo,escopo,url_origem,sigiloso)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"""
    for d in docs:
        conn.execute(insert_sql, (
            d["fonte"], d["tipo"], d["num"], d["ano"], d["orgao"], d["data"],
            d["titulo"], d["sumario"], d["texto_completo"], d["escopo"],
            d["url_origem"], d["sigiloso"],
        ))
    for r in cgu_rows:
        conn.execute(insert_sql, r)
    # Reconstroi FTS
    conn.execute("INSERT INTO documentos_fts(documentos_fts) VALUES('rebuild')")
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM documentos").fetchone()[0]
    fts = conn.execute("SELECT COUNT(*) FROM documentos_fts").fetchone()[0]
    print(f"[db  ] documentos={total}  fts={fts}")
    conn.close()
    return total


# --- Fase 3: Sync Obsidian ---

def fase_sync_obsidian() -> int:
    OBSIDIAN_TCU.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM documentos WHERE fonte='TCU' ORDER BY ano,num"
    ).fetchall()
    n_tcu = len(rows)
    n_cgu = conn.execute("SELECT COUNT(*) FROM documentos WHERE fonte='CGU'").fetchone()[0]
    conn.close()
    print(f"[sync] {n_tcu} TCU + {n_cgu} CGU → Obsidian")

    hoje = datetime.now().strftime("%Y-%m-%d")

    # index.md
    idx_path = OBSIDIAN_BASE / "index.md"
    idx_path.write_text(
        f"""---
titulo: TCU+CGU — Acervo FI-FGTS / Carteira Administrada FGTS
tipo: hub
data: {hoje}
fonte: tcu-cgu-coletor
status: ativo
area: caixa
tags: [tema/fi-fgts, tema/tcu]
---

# Acervo TCU+CGU FI-FGTS

Resultado da coleta automática do coletor `tcu-fgts-v2`. Cada doc desta pasta é uma cópia local em Markdown do acórdão/relatório capturado por palavras-chave.

- **Total TCU**: {n_tcu} documentos
- **Total CGU**: {n_cgu} documentos
- **Última atualização**: {hoje}
- **App de busca**: https://rc-tcu.vercel.app/

Notas individuais em `tcu/` e `cgu/`.
""", encoding="utf-8")

    # Limpa notas TCU antigas
    for old in OBSIDIAN_TCU.glob("*.md"):
        old.unlink()

    n_writ = 0
    for r in rows:
        ano = r["ano"] or "sem-ano"
        num = (r["num"] or "sem-num").replace("/", "-")
        slug = slugify(r["titulo"] or "")
        fname = f"{ano}--{num}--{slug}.md"
        path = OBSIDIAN_TCU / fname

        data_fmt = r["data"] or ""
        if data_fmt:
            try:
                data_fmt = datetime.fromisoformat(data_fmt[:10]).strftime("%d/%m/%Y")
            except Exception:
                pass

        texto = r["texto_completo"] or ""
        truncado = ""
        if len(texto) > MAX_TEXTO_OBSIDIAN:
            texto = texto[:MAX_TEXTO_OBSIDIAN]
            truncado = "\n\n[...truncado, ver texto completo no app]"

        titulo_safe = (r["titulo"] or "").replace('"', "'")[:200]
        url = r["url_origem"] or ""
        fm = f"""---
titulo: "{titulo_safe}"
tipo: acordao
data: {r['data'] or ''}
fonte: tcu
status: ativo
area: caixa
tags: [tema/fi-fgts, tema/tcu, status/no-acervo]
numero: "{r['num'] or ''}/{r['ano'] or ''}"
orgao: TCU
escopo: "{r['escopo'] or ''}"
url: {url}
doc_id: {r['id']}
sigiloso: {'true' if r['sigiloso'] else 'false'}
---

# {titulo_safe}

> Acervo TCU+CGU FI-FGTS — [Abrir no app](https://rc-tcu.vercel.app/doc/{r['id']})

**Tipo:** {r['tipo'] or ''}
**Órgão:** TCU{(' · ' + r['orgao']) if r['orgao'] else ''}
**Data:** {data_fmt}
**Escopo:** {r['escopo'] or ''}

---

## Texto integral

{texto}{truncado}

---
*Capturado em {hoje} via coletor automático*
"""
        try:
            path.write_text(fm, encoding="utf-8")
            n_writ += 1
        except Exception as e:
            print(f"[ERR ] {fname}: {e}", file=sys.stderr)

    print(f"[sync] {n_writ} notas escritas em {OBSIDIAN_TCU}")
    return n_writ


# --- main ---

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--download", action="store_true")
    ap.add_argument("--process", action="store_true")
    ap.add_argument("--sync", action="store_true")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()

    if args.all:
        args.download = args.process = args.sync = True
    if not (args.download or args.process or args.sync):
        ap.print_help()
        return 1

    t0 = time.time()
    if args.download:
        print("\n=== FASE 1: DOWNLOAD ===")
        fase_download()
        print(f"[t   ] download: {time.time()-t0:.0f}s")
    if args.process:
        print("\n=== FASE 2: REGEX PURO + DB ===")
        t1 = time.time()
        fase_processar()
        print(f"[t   ] process: {time.time()-t1:.0f}s")
    if args.sync:
        print("\n=== FASE 3: SYNC OBSIDIAN ===")
        t2 = time.time()
        fase_sync_obsidian()
        print(f"[t   ] sync: {time.time()-t2:.0f}s")

    print(f"\n[done] total: {time.time()-t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
