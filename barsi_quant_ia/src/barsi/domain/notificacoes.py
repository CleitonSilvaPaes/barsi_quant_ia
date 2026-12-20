"""Parser de notificacoes do celular (banco/corretora) -> eventos.

O celular envia titulo+texto da notificacao (MacroDroid/Tasker/app
proprio) e aqui classificamos: debito, credito, provento recebido ou
compra/venda de acao/FII, extraindo valor e ticker quando presentes.
"""
import json
import re
import unicodedata
from typing import Any, Dict, Optional

_RE_VALOR = re.compile(r"R\$\s*([\d.]+,\d{2})")
_RE_TICKER = re.compile(r"\b([A-Z]{4}\d{1,2})\b")


def _norm(texto: str) -> str:
    nfkd = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in nfkd if not unicodedata.combining(c)).lower()


def _valor(texto: str) -> Optional[float]:
    m = _RE_VALOR.search(texto or "")
    if not m:
        return None
    return float(m.group(1).replace(".", "").replace(",", "."))


def parse_notificacao(app: str, titulo: str, texto: str) -> Dict[str, Any]:
    completo = f"{titulo} {texto}"
    norm = _norm(completo)
    valor = _valor(completo)
    ticker_match = _RE_TICKER.search(completo.upper())
    ticker = ticker_match.group(1) if ticker_match else None

    if any(p in norm for p in ("dividendo", "jcp", "juros sobre capital",
                               "rendimento", "provento")):
        tipo = "provento"
    elif any(p in norm for p in ("compra executada", "ordem executada",
                                 "voce comprou", "compra de")) and ticker:
        tipo = "compra"
    elif any(p in norm for p in ("venda executada", "voce vendeu",
                                 "venda de")) and ticker:
        tipo = "venda"
    elif any(p in norm for p in ("debito", "compra aprovada", "pagamento",
                                 "pix enviado", "transferencia enviada",
                                 "fatura")):
        tipo = "debito"
    elif any(p in norm for p in ("credito", "pix recebido",
                                 "transferencia recebida", "deposito")):
        tipo = "credito"
    else:
        tipo = "outro"
    return {"app": app, "tipo": tipo, "valor": valor, "ticker": ticker,
            "titulo": titulo, "texto": texto}


def extrair_payload(bruto) -> Dict[str, str]:
    """Extrai app/titulo/texto mesmo se o JSON vier quebrado.

    O MacroDroid substitui as variaveis dentro do corpo montado a mao;
    aspas ou quebras de linha no texto da notificacao invalidam o JSON.
    Nesse caso recuperamos os campos por regex em vez de perder o evento.
    """
    if isinstance(bruto, (bytes, bytearray)):
        bruto = bruto.decode("utf-8", "replace")
    bruto = (bruto or "").strip()
    if not bruto:
        return {"app": "", "titulo": "", "texto": ""}
    try:
        dados = json.loads(bruto)
        if isinstance(dados, dict):
            return {k: str(dados.get(k, "") or "")
                    for k in ("app", "titulo", "texto")}
    except ValueError:
        pass
    campos = {}
    for campo in ("app", "titulo", "texto"):
        m = re.search(rf'"{campo}"\s*:\s*"(.*?)"\s*(?:,|}}|$)',
                      bruto, re.DOTALL)
        campos[campo] = m.group(1) if m else ""
    if not any(campos.values()):
        campos["texto"] = bruto
    return campos
