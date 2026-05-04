"""Extrator do dispositivo dos acórdãos.

Acórdãos do TCU seguem uma estrutura canônica no final (o "dispositivo"):
    9.1. determinar à SecexFazenda que ...
    9.1.1. confirmar os dados ...
    9.2. recomendar ao Conselho Curador ...
    9.3. dar ciência à CAIXA ...

Este módulo varre `acordao_txt`, extrai cada item numerado `9.x[.y[.z]]`
e classifica pelo verbo-chave (determinar / recomendar / dar ciência / etc).

Totalmente determinístico (regex) — sem LLM, sem custo, sem ambiguidade.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

# Captura <p ...>9.1.2. texto ...</p>
_RX_ITEM = re.compile(
    r"<p[^>]*>\s*"
    r"(9\.[0-9]+(?:\.[0-9]+)*)\.?\s*"      # numeração: 9.1, 9.1.2, 9.3.2.1 ...
    r"([^<]{10,3000})"
    r"</p>",
    re.IGNORECASE,
)

# verbo-chave no início do item → categoria
_CATEGORIAS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^\s*determinar\b", re.I),             "Determinações"),
    (re.compile(r"^\s*recomendar\b", re.I),             "Recomendações"),
    (re.compile(r"^\s*(dar\s+ciência|dar\s+ciencia)", re.I), "Ciência / Alerta"),
    (re.compile(r"^\s*alertar\b", re.I),                "Ciência / Alerta"),
    (re.compile(r"^\s*firmar\s+entendimento", re.I),    "Entendimentos firmados"),
]


@dataclass
class Pratica:
    numero: str          # ex: "9.1.2" (dispositivo) ou "" (voto/relatório)
    categoria: str       # "Determinações", "Recomendações", "Orientação (voto)"...
    texto: str           # texto limpo do item
    origem: str          # "dispositivo" | "voto" | "relatorio"
    marcador: str        # palavra-chave que disparou (vazio p/ dispositivo)
    key: str             # chave do acórdão origem
    num_acordao: str
    ano_acordao: str
    proc_norm: str
    proc_original: str
    data_sessao: str
    escopo: str


# Marcadores semânticos em texto discursivo — capturam não só orientações
# explícitas, mas também achados, constatações, insights e observações úteis
# que formam o "conhecimento prático" embutido em cada acórdão.
#
# Ordem importa: o primeiro que casar define a categoria.
_MARCADORES: list[tuple[re.Pattern[str], str, str]] = [
    # ========================================================== #
    # Boas práticas & melhores práticas explícitas               #
    # ========================================================== #
    (re.compile(r"\bboa[s]?\s+pr[áa]tica", re.I),
        "boa prática", "Boas práticas"),
    (re.compile(r"\bmelhor(?:es)?\s+pr[áa]tica", re.I),
        "melhor prática", "Boas práticas"),
    (re.compile(r"\bbenchmark", re.I),
        "benchmark", "Boas práticas"),
    (re.compile(r"\bpadr[ãa]o\s+(?:de\s+mercado|internacional)", re.I),
        "padrão de mercado", "Boas práticas"),

    # ========================================================== #
    # Recomendações informais (fora do dispositivo)              #
    # ========================================================== #
    (re.compile(r"\brecomend[áa]vel\b|\brecomenda-se\b|\brecomendamos\b|\brecomenda[çc][ãa]o\b", re.I),
        "recomendação", "Recomendações (no texto)"),

    # ========================================================== #
    # Sugestões                                                  #
    # ========================================================== #
    (re.compile(r"\bsugere-se\b|\bsugerimos\b|\bsugest[ãa]o\b|\bsugerir\b", re.I),
        "sugestão", "Sugestões"),

    # ========================================================== #
    # Achados e constatações — linguagem clássica de auditoria   #
    # ========================================================== #
    (re.compile(r"\bachado[s]?\s+(?:de\s+auditoria|relevant|principa|importante)", re.I),
        "achado", "Achados de auditoria"),
    (re.compile(r"\bverificou-se\b|\bverifica-se\b|\bverificado[s]?\s+que", re.I),
        "verificou-se", "Achados de auditoria"),
    (re.compile(r"\bconstatou-se\b|\bconstata-se\b|\bconstata[çc][ãa]o", re.I),
        "constatou-se", "Achados de auditoria"),
    (re.compile(r"\bidentificou-se\b|\bidentifica-se\b|\bidentificad[oa]s?\s+que", re.I),
        "identificou-se", "Achados de auditoria"),
    (re.compile(r"\bevidenciou-se\b|\bevidencia-se\b", re.I),
        "evidenciou-se", "Achados de auditoria"),
    (re.compile(r"\bapurou-se\b|\bapura-se\b", re.I),
        "apurou-se", "Achados de auditoria"),

    # ========================================================== #
    # Conclusões e insights do relator                           #
    # ========================================================== #
    (re.compile(r"\bconclui-se\b|\bconclus[ãa]o", re.I),
        "conclui-se", "Conclusões e insights"),
    (re.compile(r"\bobserva-se\b|\bobservou-se\b", re.I),
        "observa-se", "Conclusões e insights"),
    (re.compile(r"\bdepreende-se\b|\binfere-se\b|\bdenota-se\b", re.I),
        "depreende-se", "Conclusões e insights"),
    (re.compile(r"\bvale\s+(?:destacar|ressaltar|notar|lembrar|registrar|mencionar)", re.I),
        "vale destacar", "Conclusões e insights"),
    (re.compile(r"\bcabe\s+(?:destacar|ressaltar|registrar|observar|notar|mencionar|frisar)", re.I),
        "cabe destacar", "Conclusões e insights"),
    (re.compile(r"\bh[áa]\s+que\s+se\s+(?:destacar|ressaltar|registrar|notar)", re.I),
        "há que se destacar", "Conclusões e insights"),
    (re.compile(r"\bmerece\s+(?:destaque|nota|aten[çc][ãa]o|registro)", re.I),
        "merece destaque", "Conclusões e insights"),
    (re.compile(r"\bimporta(?:nte)?\s+(?:consignar|registrar|destacar|notar|ressaltar|frisar)", re.I),
        "importa registrar", "Conclusões e insights"),
    (re.compile(r"\bpor\s+oportuno\b", re.I),
        "por oportuno", "Conclusões e insights"),

    # ========================================================== #
    # Orientações prescritivas                                   #
    # ========================================================== #
    (re.compile(r"\bconv[ée]m\s+(?:que\s+)?(?:seja|observar|destacar|registrar|ressaltar|atentar)", re.I),
        "convém", "Orientações"),
    (re.compile(r"\bcumpre\s+(?:observar|destacar|ressaltar|registrar|consignar|salientar|frisar)", re.I),
        "cumpre observar", "Orientações"),
    (re.compile(r"\bfaz(?:-se)?\s+necess[áa]rio\b|\b[ée]\s+necess[áa]rio\b", re.I),
        "faz-se necessário", "Orientações"),
    (re.compile(r"\b[ée]\s+(?:fundamental|imprescind[íi]vel|indispens[áa]vel|essencial)\b", re.I),
        "é fundamental", "Orientações"),
    (re.compile(r"\bmostra-se\s+(?:fundamental|adequado|necess[áa]rio|essencial|oportun)", re.I),
        "mostra-se", "Orientações"),
    (re.compile(r"\boportunidade[s]?\s+de\s+melhoria", re.I),
        "oportunidade de melhoria", "Orientações"),
    (re.compile(r"\b(?:a\s+fim\s+de|com\s+(?:o\s+)?(?:objetivo|prop[óo]sito|intuito)\s+de|para)\s+(?:evitar|mitigar|prevenir|aprimorar|reduzir|assegurar|garantir)", re.I),
        "para mitigar", "Orientações"),
    (re.compile(r"\bdeve(?:r[áa]|riam|r[íi]amos)?\s+ser\s+(?:observad|adotad|priorizad|aprimorad|implementad|considerad)", re.I),
        "deve ser", "Orientações"),

    # ========================================================== #
    # Análise / entendimento do relator                          #
    # ========================================================== #
    (re.compile(r"\bentende-se\b|\bentendemos\b|\beste\s+relator\s+entende|\bentendimento\s+(?:deste|da\s+unidade|da\s+secex)", re.I),
        "entende-se", "Entendimentos do relator"),
    (re.compile(r"\ba\s+meu\s+(?:ver|juízo|entendimento)|\bno\s+meu\s+entender", re.I),
        "a meu ver", "Entendimentos do relator"),

    # ========================================================== #
    # Diagnósticos (observações negativas — contexto)            #
    # ========================================================== #
    (re.compile(r"\bfragilidade[s]?\b|\bdefici[êe]ncia[s]?\b|\bimpropri(?:edade|o)", re.I),
        "fragilidade", "Fragilidades identificadas"),
    (re.compile(r"\brisco[s]?\s+(?:de\b|elevad|significat|material|relevant|moderad|alt[oa])", re.I),
        "risco", "Riscos identificados"),
]


_RX_P = re.compile(r"<p[^>]*>([^<]{60,1500})</p>", re.IGNORECASE)


def extrai_orientacoes(txt: str, origem: str) -> list[tuple[str, str, str]]:
    """Varre parágrafos de voto/relatório procurando marcadores semânticos.

    Retorna (marcador, categoria, texto). Um mesmo parágrafo só entra uma vez
    (primeiro marcador que casar).
    """
    if not txt:
        return []
    out: list[tuple[str, str, str]] = []
    vistos: set[str] = set()
    for m in _RX_P.finditer(txt):
        para = re.sub(r"\s+", " ", m.group(1)).strip()
        if not para or para in vistos:
            continue
        # pula parágrafos que são só citação legal/numeração
        if re.match(r"^(art\.|§|inciso|\(|\d+\.)", para, re.I):
            continue
        for rx, marcador, cat in _MARCADORES:
            if rx.search(para):
                out.append((marcador, cat, para))
                vistos.add(para)
                break
    return out


def _categoria(texto: str) -> str | None:
    """Retorna a categoria (se houver verbo-chave reconhecido).

    Itens filhos (9.1.1, 9.1.2) muitas vezes não repetem o verbo — quem chama
    propaga a categoria do pai quando o próprio item não tem verbo explícito.
    """
    for rx, cat in _CATEGORIAS:
        if rx.search(texto):
            return cat
    return None


def extrai_do_acordao(txt: str) -> list[tuple[str, str, str]]:
    """Retorna (numero, categoria, texto) para cada item do dispositivo.

    Itens sem verbo-chave herdam a categoria do item pai imediato.
    Itens procedurais ("encaminhar cópia", "arquivar", "considerar cumprido")
    que não herdam nenhuma categoria conhecida são DESCARTADOS — são
    ruído de trâmite, não boas práticas.
    """
    if not txt:
        return []
    out: list[tuple[str, str, str]] = []
    cat_por_raiz: dict[str, str] = {}
    for m in _RX_ITEM.finditer(txt):
        numero = m.group(1)
        texto = re.sub(r"\s+", " ", m.group(2)).strip(" ;:")
        if not texto:
            continue
        cat = _categoria(texto)
        partes = numero.split(".")
        raiz = ".".join(partes[:2]) if len(partes) >= 2 else numero
        if cat is None:
            cat = cat_por_raiz.get(raiz)
            if cat is None:
                continue  # item procedural sem verbo reconhecido → descarta
        else:
            cat_por_raiz[raiz] = cat
        out.append((numero, cat, texto))
    return out


def todas(conn: sqlite3.Connection, escopo: str = "",
          incluir_voto: bool = True) -> list[Pratica]:
    """Retorna todas as práticas: dispositivo + orientações no voto/relatório.

    - dispositivo: itens numerados 9.x do acórdão
    - orientações: parágrafos do voto/relatório com marcadores semânticos
    """
    sql = """
        SELECT a.key, a.num_acordao, a.ano_acordao, a.proc_norm,
               a.proc_original, a.data_sessao, a.escopo,
               a.acordao_txt, a.voto_txt, a.relatorio_txt
        FROM acordaos a
    """
    params: list[str] = []
    if escopo:
        sql += " WHERE (',' || a.escopo || ',') LIKE ?"
        params.append(f"%,{escopo},%")
    sql += " ORDER BY a.data_sessao DESC"

    res: list[Pratica] = []
    for row in conn.execute(sql, params):
        meta = dict(
            key=row["key"], num_acordao=row["num_acordao"],
            ano_acordao=row["ano_acordao"], proc_norm=row["proc_norm"],
            proc_original=row["proc_original"], data_sessao=row["data_sessao"],
            escopo=row["escopo"],
        )
        # dispositivo
        for numero, cat, texto in extrai_do_acordao(row["acordao_txt"]):
            res.append(Pratica(
                numero=numero, categoria=cat, texto=texto,
                origem="dispositivo", marcador="", **meta,
            ))
        # orientações em voto e relatório
        if incluir_voto:
            for col, origem in (("voto_txt", "voto"),
                                ("relatorio_txt", "relatorio")):
                for marcador, cat, texto in extrai_orientacoes(row[col], origem):
                    res.append(Pratica(
                        numero="", categoria=cat, texto=texto,
                        origem=origem, marcador=marcador, **meta,
                    ))
    return res


def agrupa_por_categoria(praticas: list[Pratica]) -> dict[str, list[Pratica]]:
    ordem = [
        "Determinações", "Recomendações", "Recomendações (no texto)",
        "Entendimentos firmados", "Ciência / Alerta",
        "Boas práticas", "Sugestões",
        "Achados de auditoria", "Conclusões e insights",
        "Orientações", "Entendimentos do relator",
        "Fragilidades identificadas", "Riscos identificados",
    ]
    out: dict[str, list[Pratica]] = {c: [] for c in ordem}
    for p in praticas:
        if p.categoria in out:
            out[p.categoria].append(p)
    return {k: v for k, v in out.items() if v}


# Três seções macro para exibição na página. O front-end lê isto.
SECOES: list[tuple[str, str, list[str]]] = [
    (
        "decisoes",
        "Decisões do TCU",
        ["Determinações", "Recomendações", "Entendimentos firmados",
         "Ciência / Alerta"],
    ),
    (
        "orientacoes",
        "Boas práticas, insights e orientações",
        ["Boas práticas", "Sugestões", "Recomendações (no texto)",
         "Achados de auditoria", "Conclusões e insights",
         "Orientações", "Entendimentos do relator"],
    ),
    (
        "diagnosticos",
        "Fragilidades e riscos identificados",
        ["Fragilidades identificadas", "Riscos identificados"],
    ),
]


def agrupa_em_secoes(
    praticas: list[Pratica],
) -> list[dict]:
    """Retorna as 3 seções macro com seus sub-grupos populados."""
    grupos = agrupa_por_categoria(praticas)
    resultado = []
    for sid, titulo, cats in SECOES:
        sub = {c: grupos[c] for c in cats if c in grupos}
        total = sum(len(v) for v in sub.values())
        if total:
            resultado.append({
                "id": sid,
                "titulo": titulo,
                "total": total,
                "grupos": sub,
            })
    return resultado
