"""
Acervo TCU — FI-FGTS / Carteiras Administradas do FGTS.

Site FastAPI + PWA (instalável em celular) servindo a base SQLite gerada
pela Fase 3.

Executar:
    uv run uvicorn site.main:app --reload --host 0.0.0.0 --port 8000

Rotas:
    /                      → Home (stats + lista de processos + busca)
    /busca?q=...           → Resultados do FTS5
    /processo/{proc_norm}  → Linha do tempo do processo
    /acordao/{key}         → Texto integral do acórdão
    /manifest.json         → PWA manifest
    /sw.js                 → Service worker
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import json
import urllib.error
import urllib.request

from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db as dbmod
from . import praticas as praticas_mod

BASE = Path(__file__).resolve().parent

app = FastAPI(title="Acervo TCU FI-FGTS")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")


# ---- Limpeza de HTML vindo do CSV do TCU ---- #
# Os campos ACORDAO/RELATORIO/VOTO vêm com wrappers custom e tags HTML simples.
# Preservamos <p>, <b>, <i>, <br>, <strong>, <em>, <ul>, <ol>, <li> e removemos
# o resto, para que o navegador renderize parágrafos em vez de mostrar o markup.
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
            # reescreve sem atributos (remove class="#Acordao-VISTOS...")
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


@app.get("/processos", response_class=HTMLResponse)
def processos_list(request: Request):
    with dbmod.get_conn() as conn:
        procs = dbmod.list_processos(conn)
        ctx = _common(conn)
        ctx["processos"] = procs
    return templates.TemplateResponse(request, "index.html", ctx)


@app.get("/", response_class=HTMLResponse)
@app.get("/busca", response_class=HTMLResponse)
def busca(
    request: Request,
    q: str = "",
    ano: str = "",
    colegiado: str = "",
    relator: str = "",
    tipo: str = "",
    escopo: str = "",
    ativo: str = "",
):
    with dbmod.get_conn() as conn:
        rows = dbmod.search_acordaos(
            conn,
            q=q, ano=ano, colegiado=colegiado, relator=relator, tipo=tipo,
            escopo=escopo, ativo=ativo,
        )
        ctx = _common(conn)
        q_efetivo = f'{q} "{ativo}"'.strip() if ativo else q
        ctx.update({
            "rows": rows, "q": q, "ano": ano,
            "colegiado": colegiado, "relator": relator, "tipo": tipo,
            "escopo": escopo, "ativo": ativo,
            "fts_query": dbmod.build_fts_query(q_efetivo),
        })
    return templates.TemplateResponse(request, "busca.html", ctx)


@app.get("/processo/{proc_norm}", response_class=HTMLResponse)
def processo(request: Request, proc_norm: str):
    with dbmod.get_conn() as conn:
        p = dbmod.get_processo(conn, proc_norm)
        if not p:
            return HTMLResponse("Processo não encontrado", status_code=404)
        acs = dbmod.get_acordaos_do_processo(conn, proc_norm)
        ctx = _common(conn)
        ctx.update({"p": p, "acordaos": acs})
    return templates.TemplateResponse(request, "processo.html", ctx)


@app.get("/praticas", response_class=HTMLResponse)
def praticas(request: Request, escopo: str = "", categoria: str = "",
             ativo: str = ""):
    with dbmod.get_conn() as conn:
        ps = praticas_mod.todas(conn, escopo=escopo)
        if categoria:
            ps = [p for p in ps if p.categoria == categoria]
        if ativo:
            alvo = ativo.lower()
            ps = [p for p in ps if alvo in p.texto.lower()]
        secoes = praticas_mod.agrupa_em_secoes(ps)
        # Também passa o grouping plano pra preencher o <select> de categoria
        grupos = praticas_mod.agrupa_por_categoria(ps)
        ctx = _common(conn)
        ctx.update({
            "secoes": secoes, "grupos": grupos,
            "escopo": escopo, "categoria": categoria, "ativo": ativo,
            "total": len(ps),
        })
    return templates.TemplateResponse(request, "praticas.html", ctx)


@app.get("/acordao/{key}", response_class=HTMLResponse)
def acordao(request: Request, key: str):
    with dbmod.get_conn() as conn:
        a = dbmod.get_acordao(conn, key)
        if not a:
            return HTMLResponse("Acórdão não encontrado", status_code=404)
        ctx = _common(conn)
        ctx["a"] = a
    return templates.TemplateResponse(request, "acordao.html", ctx)


# ------- /consultar — análise jurisprudencial por IA ----------- #

_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"
_MODEL = "claude-haiku-4-5"          # rápido, econômico, suficiente para RAG

_SYS = (
    "Especialista em jurisprudência TCU sobre FI-FGTS e Carteiras Administradas FGTS. "
    "Responda em HTML (use <p><strong><ul><li>). "
    "Estrutura obrigatória: (1) síntese do posicionamento do TCU, "
    "(2) casos análogos com número do acórdão em negrito e 2 linhas por caso, "
    "(3) cautelas. Máx 350 palavras. Não repita a matéria."
)

_REWRITE_SYS = (
    "Você é um revisor de textos jurídicos em português brasileiro. "
    "Sua tarefa:\n"
    "1. Corrija TODA a ortografia — inclua acentos obrigatórios (ação, não, é, são, operação, "
    "visão, incorporação, incidência, etc.) e maiúsculas onde necessário.\n"
    "2. Corrija gramática e pontuação.\n"
    "3. Reescreva em linguagem formal e objetiva, adequada para registro jurídico-institucional.\n"
    "4. Organize em frases curtas e claras, mantendo exatamente o conteúdo original — "
    "não acrescente nem remova informações.\n"
    "Retorne APENAS o texto corrigido, sem comentários ou explicações."
)


def _call_api(api_key: str, system: str, user_content: str, max_tokens: int = 900) -> str:
    """Chama a API Anthropic via urllib (stdlib — sem dependências externas)."""
    payload = {
        "model": _MODEL,
        "max_tokens": max_tokens,
        "system": system,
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
    with urllib.request.urlopen(req, timeout=45) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    return result["content"][0]["text"]


def _build_context(rows) -> str:
    """Monta contexto compacto com os acórdãos recuperados pelo FTS."""
    partes = []
    for r in rows:
        num = f"Ac {r['num_acordao']}/{r['ano_acordao']}"
        sumario = (r["sumario"] or "").strip()[:400]
        acordao = (r["acordao_txt"] or "").strip()[:1500]
        voto = (r["voto_txt"] or "").strip()[:800]
        partes.append(f"[{num}] {sumario}\nDecisão: {acordao}\nVoto: {voto}")
    return "\n\n---\n\n".join(partes)


@app.get("/consultar", response_class=HTMLResponse)
def consultar_form(request: Request):
    with dbmod.get_conn() as conn:
        ctx = _common(conn)
    ctx.update({"materia": "", "materia_reescrita": "",
                "resposta": None, "fontes": [], "erro": None})
    return templates.TemplateResponse(request, "consultar.html", ctx)


@app.post("/consultar", response_class=HTMLResponse)
def consultar_post(request: Request, materia: str = Form(...)):
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    with dbmod.get_conn() as conn:
        ctx = _common(conn)
        fontes = dbmod.search_acordaos(conn, q=materia, limit=5) if materia.strip() else []

    resposta = None
    materia_reescrita = materia
    erro = None

    if not materia.strip():
        erro = "Descreva a matéria antes de consultar."
    elif not api_key:
        erro = "Chave ANTHROPIC_API_KEY não configurada no servidor."
    else:
        try:
            # Passo 1 — reescrever/corrigir a matéria (barato: ~150 tokens)
            materia_reescrita = _call_api(api_key, _REWRITE_SYS, materia, max_tokens=300)

            # Passo 2 — análise jurisprudencial com contexto FTS
            contexto = _build_context(fontes) if fontes else "(Sem acórdãos recuperados.)"
            user_msg = f"Matéria:\n{materia_reescrita}\n\nJurisprudência TCU:\n\n{contexto}"
            resposta = _call_api(api_key, _SYS, user_msg, max_tokens=900)

        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="ignore")[:300]
            erro = f"Erro HTTP {exc.code}: {body}"
        except Exception as exc:
            erro = f"Erro ao consultar a IA: {exc}"

    ctx.update({
        "materia": materia,
        "materia_reescrita": materia_reescrita,   # versão formal — usada no histórico
        "resposta": resposta,
        "fontes": fontes,
        "erro": erro,
    })
    return templates.TemplateResponse(request, "consultar.html", ctx)


# ------- Sincronização entre dispositivos (Vercel Blob) ----------- #

_BLOB_PUT_BASE = "https://blob.vercel-storage.com"
_BLOB_GET_BASE = "https://7majaers1cbdd3rr.public.blob.vercel-storage.com"
_PIN_RE = re.compile(r"^[a-zA-Z0-9]{4,20}$")


@app.post("/sync/{pin}")
async def sync_push(request: Request, pin: str):
    """Salva o histórico de consultas no Vercel Blob para sincronização entre dispositivos."""
    if not _PIN_RE.match(pin):
        return JSONResponse(
            {"erro": "PIN inválido: use 4–20 caracteres alfanuméricos."}, status_code=400
        )
    blob_token = os.environ.get("BLOB_READ_WRITE_TOKEN", "")
    if not blob_token:
        return JSONResponse({"erro": "Sincronização não configurada no servidor."}, status_code=503)

    body = await request.body()
    if len(body) > 512_000:          # 512 KB — proteção contra abuso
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
    except Exception as exc:
        return JSONResponse({"erro": str(exc)}, status_code=500)


@app.get("/sync/config")
def sync_config():
    """Retorna a URL base pública do Blob para o frontend."""
    return JSONResponse({"blob_base": _BLOB_GET_BASE})


# ------- PWA endpoints (servidos da raiz) ----------- #

@app.get("/manifest.json")
def manifest():
    return FileResponse(BASE / "static" / "manifest.json",
                        media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    return FileResponse(BASE / "static" / "sw.js",
                        media_type="application/javascript")
