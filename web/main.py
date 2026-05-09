"""TCU+CGU · FI-FGTS / Carteira Administrada do FGTS — App v2.

Backend FastAPI servindo:
  - /                  → Pesquisa IA (tela principal)
  - /busca             → Busca textual FTS5 (fallback)
  - /doc/{id}          → Documento individual
  - /consultar (POST)  → Endpoint da pesquisa IA
  - /sync/...          → Sincronização Vercel Blob
  - PWA endpoints
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db as dbmod

BASE = Path(__file__).resolve().parent

app = FastAPI(title="TCU+CGU · FI-FGTS")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")


# ---- Limpeza de HTML herdada do CSV TCU ---- #
_TAG_WRAPPERS = re.compile(
    r"</?(processo_tcu|acordao_decisao_tcu|relatorio_tcu|voto_tcu)[^>]*>",
    re.IGNORECASE,
)
_ALLOWED = {"p", "b", "i", "br", "strong", "em", "ul", "ol", "li"}
_TAG = re.compile(r"</?([a-zA-Z][a-zA-Z0-9]*)(\s[^>]*)?>")


def limpa_html(txt: str | None) -> str:
    if not txt:
        return ""
    s = _TAG_WRAPPERS.sub("", txt)

    def _keep(m: re.Match[str]) -> str:
        tag = m.group(1).lower()
        if tag in _ALLOWED:
            slash = "/" if m.group(0).startswith("</") else ""
            return f"<{slash}{tag}>"
        return ""

    return _TAG.sub(_keep, s)


templates.env.filters["limpa_html"] = limpa_html


def _common(conn) -> dict:
    return {
        "stats": dbmod.stats(conn),
        "facets": dbmod.facets(conn),
    }


# ===================== Telas =====================

@app.get("/", response_class=HTMLResponse)
def consultar_form(request: Request):
    with dbmod.get_conn() as conn:
        ctx = _common(conn)
    ctx.update({
        "materia": "",
        "resposta": None,
        "documentos_citados": [],
        "fontes": [],
        "filtros": {"ano": "", "fonte": "", "tipo": "", "escopo": ""},
        "erro": None,
    })
    return templates.TemplateResponse(request, "consultar.html", ctx)


@app.get("/busca", response_class=HTMLResponse)
def busca(
    request: Request,
    q: str = "",
    ano: str = "",
    fonte: str = "",
    tipo: str = "",
    escopo: str = "",
):
    with dbmod.get_conn() as conn:
        rows = dbmod.search_documentos(
            conn, q=q, ano=ano, fonte=fonte, tipo=tipo, escopo=escopo, limit=100,
        )
        ctx = _common(conn)
        ctx.update({
            "rows": rows, "q": q, "ano": ano, "fonte": fonte,
            "tipo": tipo, "escopo": escopo,
            "fts_query": dbmod.build_fts_query(q),
        })
    return templates.TemplateResponse(request, "busca.html", ctx)


@app.get("/doc/{doc_id}", response_class=HTMLResponse)
def doc_view(request: Request, doc_id: int):
    with dbmod.get_conn() as conn:
        d = dbmod.get_documento(conn, doc_id)
        if not d:
            return HTMLResponse("Documento não encontrado", status_code=404)
        ctx = _common(conn)
        ctx["d"] = d
    return templates.TemplateResponse(request, "doc.html", ctx)


# ===================== /consultar (IA) =====================

_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"
_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-7")

_SYSTEM_PROMPT = (
    "Você é especialista em fundos estruturados públicos brasileiros — "
    "FI-FGTS (Fundo de Investimento do FGTS, Lei 11.491/2007) e Carteiras "
    "Administradas do FGTS — com domínio profundo de jurisprudência do TCU "
    "e relatórios de auditoria da CGU.\n\n"
    "Sua tarefa: para a matéria descrita pelo usuário, analisar EXCLUSIVAMENTE "
    "os documentos fornecidos no contexto e responder em HTML estruturado "
    "(use <p>, <strong>, <ul>, <li>, <h3>):\n\n"
    "1. <h3>Veredicto</h3>: o tema é tratado nesses documentos? (sim / parcialmente / não)\n"
    "2. <h3>Síntese</h3>: principais posições do TCU e da CGU (até 200 palavras)\n"
    "3. <h3>Documentos citados</h3>: lista <ul> com [ID:N] de cada documento "
    "referenciado, num formato como '<li>[ID:42] Acórdão TCU 1234/2020 — breve "
    "explicação do que ele diz sobre o tema.</li>'\n"
    "4. <h3>Recomendação prática</h3>: 1-2 parágrafos com orientação para a "
    "decisão da CAIXA, incluindo cautelas e divergências.\n\n"
    "REGRAS CRÍTICAS:\n"
    "- Cite apenas IDs presentes no contexto. Inventar acórdão ou relatório é "
    "erro grave.\n"
    "- Se nenhum documento aborda o tema, diga 'não' no veredicto e oriente "
    "ampliação da pesquisa.\n"
    "- Máx 500 palavras totais."
)


def _call_anthropic(api_key: str, user_content: str, max_tokens: int = 1500) -> str:
    payload = {
        "model": _MODEL,
        "max_tokens": max_tokens,
        "system": [
            {
                "type": "text",
                "text": _SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "messages": [{"role": "user", "content": user_content}],
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        _ANTHROPIC_URL,
        data=data,
        headers={
            "x-api-key": api_key,
            "anthropic-version": _ANTHROPIC_VERSION,
            "content-type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    return result["content"][0]["text"]


def _build_context(rows) -> tuple[str, list[int]]:
    """Monta contexto e retorna (texto, ids_validos)."""
    partes = []
    ids = []
    for r in rows:
        ids.append(r["id"])
        snippet = (r["sumario"] or "")[:300]
        texto = (r["texto_completo"] or "")[:2200]
        partes.append(
            f"[ID:{r['id']}] {r['fonte']} — {r['titulo']}\n"
            f"Órgão: {r['orgao'] or '—'} · Data: {r['data'] or r['ano'] or '—'} "
            f"· Escopo: {r['escopo'] or '—'}\n"
            f"Sumário: {snippet}\n"
            f"Trecho: {texto}"
        )
    return "\n\n---\n\n".join(partes), ids


_ID_RE = re.compile(r"\[ID:(\d+)\]")


@app.post("/consultar", response_class=HTMLResponse)
def consultar_post(
    request: Request,
    materia: str = Form(...),
    ano: str = Form(""),
    fonte: str = Form(""),
    tipo: str = Form(""),
    escopo: str = Form(""),
):
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")

    with dbmod.get_conn() as conn:
        ctx = _common(conn)
        fontes = dbmod.search_documentos(
            conn, q=materia, ano=ano, fonte=fonte, tipo=tipo, escopo=escopo, limit=10,
        ) if materia.strip() else []

    resposta = None
    documentos_citados = []
    erro = None

    if not materia.strip():
        erro = "Descreva a matéria antes de consultar."
    elif not api_key:
        erro = ("Chave ANTHROPIC_API_KEY não configurada no servidor. "
                "Pesquisa IA indisponível — use /busca como fallback.")
    elif not fontes:
        erro = ("Nenhum documento do acervo casa com essa matéria. "
                "Refine os termos ou afrouxe os filtros.")
    else:
        contexto, ids_validos = _build_context(fontes)
        ids_set = set(ids_validos)
        try:
            user_msg = (
                f"Matéria a analisar:\n{materia.strip()}\n\n"
                f"Documentos do acervo (use APENAS estes IDs ao citar):\n\n{contexto}"
            )
            resposta = _call_anthropic(api_key, user_msg)
            citados = {int(m) for m in _ID_RE.findall(resposta or "")}
            invalidos = citados - ids_set
            if invalidos:
                # 1 retry com aviso explícito
                aviso = (
                    f"\n\nATENÇÃO: você citou IDs que não estão no contexto: "
                    f"{sorted(invalidos)}. Reescreva citando APENAS IDs válidos: "
                    f"{sorted(ids_set)}."
                )
                resposta = _call_anthropic(api_key, user_msg + aviso)
                citados = {int(m) for m in _ID_RE.findall(resposta or "")} & ids_set

            with dbmod.get_conn() as conn2:
                documentos_citados = dbmod.get_documentos_by_ids(
                    conn2, sorted(citados & ids_set)
                )
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="ignore")[:300]
            erro = f"Erro HTTP {exc.code}: {body}"
        except Exception as exc:  # noqa: BLE001
            erro = f"Erro ao consultar a IA: {exc}"

    ctx.update({
        "materia": materia,
        "resposta": resposta,
        "documentos_citados": documentos_citados,
        "fontes": fontes,
        "filtros": {"ano": ano, "fonte": fonte, "tipo": tipo, "escopo": escopo},
        "erro": erro,
    })
    return templates.TemplateResponse(request, "consultar.html", ctx)


# ===================== Sync (Vercel Blob) =====================

_BLOB_PUT_BASE = "https://blob.vercel-storage.com"
_BLOB_GET_BASE = "https://7majaers1cbdd3rr.public.blob.vercel-storage.com"
_PIN_RE = re.compile(r"^[a-zA-Z0-9]{4,20}$")


@app.post("/sync/{pin}")
async def sync_push(request: Request, pin: str):
    if not _PIN_RE.match(pin):
        return JSONResponse(
            {"erro": "PIN inválido: use 4–20 caracteres alfanuméricos."}, status_code=400
        )
    blob_token = os.environ.get("BLOB_READ_WRITE_TOKEN", "")
    if not blob_token:
        return JSONResponse({"erro": "Sincronização não configurada."}, status_code=503)

    body = await request.body()
    if len(body) > 512_000:
        return JSONResponse({"erro": "Payload muito grande."}, status_code=413)

    url = f"{_BLOB_PUT_BASE}/historico/{pin}.json"
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {blob_token}",
            "Content-Type": "application/json",
            "x-content-type": "application/json",
            "x-add-random-suffix": "0",
        },
        method="PUT",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
        return JSONResponse({"ok": True})
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="ignore")[:200]
        return JSONResponse({"erro": f"HTTP {exc.code}: {err_body}"}, status_code=500)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"erro": str(exc)}, status_code=500)


@app.get("/sync/config")
def sync_config():
    return JSONResponse({"blob_base": _BLOB_GET_BASE})


# ===================== PWA =====================

@app.get("/manifest.json")
def manifest():
    return FileResponse(
        BASE / "static" / "manifest.json",
        media_type="application/manifest+json",
    )


@app.get("/sw.js")
def service_worker():
    return FileResponse(
        BASE / "static" / "sw.js",
        media_type="application/javascript",
    )
