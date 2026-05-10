"""Coletor CGU — Portal da Transparência.

Lista relatórios de auditoria CGU paginadamente, baixa PDFs, extrai texto,
filtra por menção a 'FI-FGTS' OU 'Carteira Administrada do FGTS' e insere
no acervo unificado (data/acervo.db).

Uso:
    PORTAL_TRANSPARENCIA_KEY=xxx python coletor/cgu_collector.py [--limit-pages N]

Sem chave configurada → script aborta com mensagem (modo no-op).

Refs:
    - API: https://api.portaldatransparencia.gov.br/swagger-ui/index.html
    - Endpoint: /api-de-dados/auditorias  (paginação 1..N, header chave-api-dados)
    - Rate limit: 30 req/min com chave; 6 req/min sem
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "acervo.db"
RAW_DIR = ROOT / "data" / "raw" / "cgu"
RAW_DIR.mkdir(parents=True, exist_ok=True)

API_BASE = "https://api.portaldatransparencia.gov.br/api-de-dados/auditorias"
USER_AGENT = "tcu-cgu-fi-fgts/2.0 (+github.com/RodrigoCoelho1/tcu-fgts)"

# Regex de filtro de escopo
RE_FI_FGTS = re.compile(r"\bFI[\s\-/]?FGTS\b", re.IGNORECASE)
RE_CARTEIRA_FGTS = re.compile(
    r"\bCarteira[s]?\s+Administrada[s]?(\s+do)?\s+FGTS\b|\bCA[\s\-]?FGTS\b",
    re.IGNORECASE,
)


def classifica_escopo(texto: str) -> str | None:
    has_fi = bool(RE_FI_FGTS.search(texto))
    has_ca = bool(RE_CARTEIRA_FGTS.search(texto))
    if has_fi and has_ca:
        return "ambos"
    if has_fi:
        return "fi-fgts"
    if has_ca:
        return "carteira-fgts"
    return None


def http_get_json(url: str, key: str, retry: int = 2) -> list:
    req = urllib.request.Request(
        url,
        headers={
            "chave-api-dados": key,
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    for attempt in range(retry + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < retry:
                time.sleep(15)
                continue
            raise


def http_download(url: str, dest: Path) -> bool:
    """Baixa um arquivo. Retorna True se sucesso."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=60) as resp:
            dest.write_bytes(resp.read())
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  ⚠️  falha ao baixar {url}: {exc}")
        return False


def extrai_texto_pdf(pdf_path: Path) -> str:
    """Extrai texto de PDF. Tenta pdfminer.six, depois pypdf."""
    try:
        from pdfminer.high_level import extract_text  # type: ignore
        return extract_text(str(pdf_path)) or ""
    except ImportError:
        pass
    try:
        from pypdf import PdfReader  # type: ignore
        reader = PdfReader(str(pdf_path))
        return "\n".join(p.extract_text() or "" for p in reader.pages)
    except ImportError:
        print("⚠️  Instale pdfminer.six ou pypdf para extrair texto de PDFs.")
        return ""
    except Exception as exc:  # noqa: BLE001
        print(f"  ⚠️  falha ao extrair texto: {exc}")
        return ""


def lista_auditorias(key: str, max_paginas: int = 500) -> list[dict]:
    """Lista todas as auditorias paginadamente."""
    todos: list[dict] = []
    for pagina in range(1, max_paginas + 1):
        url = f"{API_BASE}?pagina={pagina}"
        try:
            lote = http_get_json(url, key)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                print(f"❌ 401 — chave inválida.")
                sys.exit(1)
            print(f"⚠️  HTTP {exc.code} na página {pagina}: parando.")
            break
        if not lote:
            print(f"  página {pagina}: vazia. Total acumulado: {len(todos)}")
            break
        todos.extend(lote)
        print(f"  página {pagina}: +{len(lote)} (acum {len(todos)})")
        time.sleep(2.5)  # respeita rate limit 30 req/min
    return todos


def ja_existe(conn: sqlite3.Connection, num: str, ano: str) -> bool:
    r = conn.execute(
        "SELECT 1 FROM documentos WHERE fonte='CGU' AND num=? AND ano=? LIMIT 1",
        (num, ano),
    ).fetchone()
    return r is not None


def processa_auditoria(
    conn: sqlite3.Connection, item: dict
) -> str | None:
    """Processa um item de auditoria CGU. Retorna escopo se inserido, senão None."""
    num = str(item.get("numeroOrdemServico") or item.get("numero") or item.get("id") or "")
    ano = str(item.get("ano") or item.get("anoOrdemServico") or "")
    titulo = (
        item.get("titulo")
        or item.get("nome")
        or item.get("objeto")
        or f"Auditoria CGU {num}/{ano}"
    )
    link_pdf = (
        item.get("linkPDF")
        or item.get("urlRelatorio")
        or item.get("link")
    )
    if not link_pdf:
        return None

    if num and ano and ja_existe(conn, num, ano):
        return None

    pdf_path = RAW_DIR / f"cgu_{ano}_{num}.pdf"
    if not pdf_path.exists():
        if not http_download(link_pdf, pdf_path):
            return None

    texto = extrai_texto_pdf(pdf_path)
    if not texto.strip():
        # pode ser PDF escaneado — futuro: OCR via ocrmypdf
        return None

    full = f"{titulo}\n{texto}"
    escopo = classifica_escopo(full)
    if not escopo:
        # libera espaço se não interessa
        try:
            pdf_path.unlink()
        except OSError:
            pass
        return None

    orgao = item.get("orgao") or item.get("unidadeAuditada") or ""
    data = item.get("dataPublicacao") or item.get("data") or ""

    conn.execute(
        """INSERT INTO documentos
           (fonte, tipo, num, ano, orgao, data, titulo, sumario,
            texto_completo, escopo, url_origem, sigiloso)
           VALUES ('CGU', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
        (
            "Auditoria",
            num,
            ano,
            orgao,
            data,
            titulo,
            texto[:600],
            texto,
            escopo,
            link_pdf,
        ),
    )
    conn.commit()
    return escopo


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit-pages", type=int, default=500)
    args = ap.parse_args()

    key = os.environ.get("PORTAL_TRANSPARENCIA_KEY", "").strip()
    if not key:
        print("ℹ️  PORTAL_TRANSPARENCIA_KEY não definida — coletor CGU em modo no-op.")
        print("   Registre-se em https://api.portaldatransparencia.gov.br/ para obter chave.")
        return 0

    if not DB_PATH.exists():
        print(f"❌ {DB_PATH} não existe. Rode antes: python coletor/migrate_to_v2.py")
        return 1

    print(f"📥 Listando auditorias CGU (até {args.limit_pages} páginas)…")
    auditorias = lista_auditorias(key, max_paginas=args.limit_pages)
    print(f"✅ {len(auditorias)} auditorias listadas no total.")

    conn = sqlite3.connect(DB_PATH)
    n_match = 0
    for i, item in enumerate(auditorias, 1):
        if i % 50 == 0:
            print(f"  processado {i}/{len(auditorias)} (matches: {n_match})")
        try:
            escopo = processa_auditoria(conn, item)
            if escopo:
                n_match += 1
                print(f"  ✓ MATCH ({escopo}): OS {item.get('numeroOrdemServico')}/{item.get('ano')}")
        except Exception as exc:  # noqa: BLE001
            print(f"  ⚠️  erro em item: {exc}")
        time.sleep(0.3)

    conn.close()
    print(f"✅ Concluído. {n_match} relatórios CGU adicionados ao acervo.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
