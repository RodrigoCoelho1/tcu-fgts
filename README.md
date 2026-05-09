# TCU+CGU · FI-FGTS / Carteira Administrada do FGTS (v2)

Acervo unificado de jurisprudência do **TCU** e relatórios de auditoria da **CGU**
filtrados por menção a `FI-FGTS` ou `Carteira Administrada do FGTS`, com pesquisa
por IA (Claude Sonnet 4.7) e busca textual FTS5 como fallback.

URL: <https://rc-tcu.vercel.app>

## Stack

- FastAPI (Python 3.12) servindo no Vercel via `@vercel/python`
- SQLite + FTS5 embarcado (`data/acervo.db`)
- Frontend Jinja2 + CSS estático + PWA
- Atualização: GitHub Actions (cron mensal)

## Variáveis de ambiente (Vercel)

| Variável | Obrigatória? | Para quê |
|---|---|---|
| `ANTHROPIC_API_KEY` | sim para `/consultar` | Pesquisa IA. Gere em <https://console.anthropic.com/> |
| `ANTHROPIC_MODEL` | não (default `claude-sonnet-4-7`) | Permite trocar modelo |
| `BLOB_READ_WRITE_TOKEN` | não | Sincronização do histórico entre dispositivos |
| `PORTAL_TRANSPARENCIA_KEY` | não (mas ativa CGU) | Coleta CGU. Registro grátis em <https://api.portaldatransparencia.gov.br/> |

## Para ativar 100% (passos do dono)

1. Gerar nova `ANTHROPIC_API_KEY` em <https://console.anthropic.com/> e setar no Vercel
2. Registrar conta em <https://api.portaldatransparencia.gov.br/swagger-ui/index.html>
   e setar `PORTAL_TRANSPARENCIA_KEY` no GitHub Secrets do repositório
3. Disparar o workflow `Atualizar acervo TCU+CGU` manualmente uma vez (Actions → Run workflow)

## Pipeline de coleta

```
coletor/migrate_to_v2.py     # rebuilda data/acervo.db a partir de data/tcu.db
coletor/cgu_collector.py     # ingere CGU via API Portal Transparência (no-op sem chave)
coletor/atualizar_tudo.py    # wrapper usado pelo cron mensal
```

## Schema

Tabela única `documentos`:

```sql
id, fonte ('TCU'|'CGU'), tipo, num, ano, orgao, data,
titulo, sumario, texto_completo, escopo ('fi-fgts'|'carteira-fgts'|'ambos'),
url_origem, sigiloso
```

Tabela `documentos_fts` (FTS5) indexa `titulo + texto_completo`.

## Desenvolvimento local

```bash
pip install -r requirements.txt
python coletor/migrate_to_v2.py
uvicorn web.main:app --reload --port 8000
```
