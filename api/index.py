"""Entry-point para Vercel (@vercel/python).

O Vercel procura uma variável chamada `app` exportada por este arquivo
e a serve como ASGI. Reaproveitamos integralmente o FastAPI definido
em web/main.py — nada de duplicação.
"""

from web.main import app  # noqa: F401
