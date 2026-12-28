"""Coleta automatica de proventos anunciados na B3 (acoes e FIIs).

Fonte oficial e gratuita: o endpoint publico de empresas listadas da B3
(sistemaswebb3-listados), o mesmo que alimenta a pagina de proventos de
cada companhia. Sem isso, a tabela proventos_anunciados so tinha o que
fosse semeado a mao e envelhecia em silencio.

Limite conhecido da fonte, medido em 2026-12-21 para acoes e em
2026-12-26 para FIIs: o endpoint so lista o provento depois que a
data-com passa. Ele nao avisa a data-com futura (isso vem do coletor
de anuncios oficiais, services/anuncios_oficiais), mas garante o
alerta de pagamento de tudo que ja
foi deliberado -- inclusive parcelas que a semeadura manual nao
conhecia. Nos FIIs a deliberacao cai no proprio dia da data-com
(fim do mes) e o pagamento vem ~11-14 dias depois, entao o alerta de
pagamento chega com folga; a data-com do mes seguinte so aparece
depois de passar. Recibos de subscricao (classe R..M.. no ISIN)
repetem o mesmo rendimento e ficam fora: vale a cota principal
(classe CTF), que e o ticker 11 da carteira.
"""
import base64
import json
import urllib.request
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from barsi.services import cobertura_coletores as cobertura

URL = ("https://sistemaswebb3-listados.b3.com.br/listedCompaniesProxy/"
       "CompanyCall/GetListedSupplementCompany/{payload}")
URL_FUNDOS = ("https://sistemaswebb3-listados.b3.com.br/fundsProxy/"
              "fundsCall/GetListedSupplementFunds/{payload}")

# Classe no ISIN (BR + codigo + classe) -> sufixo do ticker.
CLASSE_PARA_SUFIXO = {"ACNOR": "3", "ACNPR": "4", "ACNPA": "5", "ACNPB": "6"}
LABEL_PARA_TIPO = {
    "DIVIDENDO": "dividendo",
    "JRS CAP PROPRIO": "jcp",
    "RENDIMENTO": "rendimento",
}


def _data(texto: Optional[str]) -> Optional[date]:
    try:
        return datetime.strptime(texto or "", "%d/%m/%Y").date()
    except ValueError:
        return None


def _valor(texto: Optional[str]) -> Optional[float]:
    try:
        return float((texto or "").replace(".", "").replace(",", "."))
    except ValueError:
        return None


def extrair_anunciados(payload: Any, tickers: List[str],
                       hoje: Optional[date] = None) -> List[Dict[str, Any]]:
    """Filtra cashDividends da B3 para os tickers pedidos, pagamento futuro."""
    return _extrair(payload, tickers, hoje=hoje, somente_futuros=True)


def extrair_historico(payload: Any, tickers: List[str]) -> List[Dict[str, Any]]:
    """Todos os cashDividends que a B3 lista para a classe, sem corte.

    Inclui pagamento passado: e a materia-prima da base de 12 meses do
    feedback do DSS (proventos_oficiais). Limite medido em 2026-12-28:
    o endpoint lista deliberacoes vigentes/recentes, nao anos de
    historico -- o que ele nao lista, nao e inventado aqui.
    """
    return _extrair(payload, tickers, somente_futuros=False)


def _extrair(payload: Any, tickers: List[str],
             hoje: Optional[date] = None,
             somente_futuros: bool = True) -> List[Dict[str, Any]]:
    registros, _ignorados = _extrair_detalhado(
        payload, tickers, hoje=hoje, somente_futuros=somente_futuros)
    return registros


def _extrair_detalhado(
        payload: Any, tickers: List[str],
        hoje: Optional[date] = None,
        somente_futuros: bool = True
        ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Registros extraidos + itens ignorados com motivo (cobertura).

    Mesma regra conservadora de sempre; o que mudava em silencio
    (recibo de subscricao, outra classe, tipo desconhecido, duplicado)
    agora sai nomeado para o relatorio de cobertura por emissor.
    """
    hoje = hoje or date.today()
    desejados = {t.strip().upper() for t in tickers}
    registros: List[Dict[str, Any]] = []
    ignorados: List[Dict[str, Any]] = []
    vistos = set()
    empresas = payload if isinstance(payload, list) else [payload]
    for empresa in empresas:
        if not isinstance(empresa, dict):
            continue
        for item in empresa.get("cashDividends") or []:
            isin = (item.get("isinCode") or "").upper()
            rotulo = str(item.get("label") or "")
            detalhe = (f"{rotulo} {item.get('rate') or ''} "
                       f"pag. {item.get('paymentDate') or ''}").strip()
            chave = ":".join([isin, rotulo, str(item.get("rate") or ""),
                              str(item.get("lastDatePrior") or ""),
                              str(item.get("paymentDate") or "")])

            def ignorar(emissor: str, motivo: str) -> None:
                ignorados.append({"emissor": emissor, "chave": chave,
                                  "motivo": motivo, "detalhe": detalhe})

            if len(isin) < 12:
                ignorar(isin[2:6] or "desconhecido", "isin_invalido")
                continue
            codigo, classe = isin[2:6], isin[6:11]
            # Cota principal de FII (CTF..) -> ticker 11; recibos de
            # subscricao (R..M..) repetem o rendimento e ficam fora.
            sufixo = CLASSE_PARA_SUFIXO.get(classe)
            if sufixo is None and classe.startswith("CTF"):
                sufixo = "11"
            if sufixo is None:
                ignorar(codigo, "classe_nao_principal")
                continue
            ticker = codigo + sufixo
            if ticker not in desejados:
                ignorar(ticker, "ticker_fora_da_carteira")
                continue
            pagamento = _data(item.get("paymentDate"))
            valor = _valor(item.get("rate"))
            tipo = LABEL_PARA_TIPO.get(rotulo.upper())
            if pagamento is None:
                ignorar(ticker, "sem_data_pagamento")
                continue
            if valor is None or valor <= 0:
                ignorar(ticker, "sem_valor")
                continue
            if tipo is None:
                ignorar(ticker, "tipo_desconhecido")
                continue
            if somente_futuros and pagamento < hoje:
                ignorar(ticker, "pagamento_passado")
                continue
            data_com = _data(item.get("lastDatePrior"))
            chave_registro = (ticker, tipo, valor,
                              data_com.isoformat() if data_com else None,
                              pagamento.isoformat())
            if chave_registro in vistos:
                ignorar(ticker, "duplicado_na_fonte")
                continue
            vistos.add(chave_registro)
            registros.append({
                "ticker": ticker, "tipo": tipo, "valor_por_acao": valor,
                "data_com": data_com.isoformat() if data_com else None,
                "data_pagamento": pagamento.isoformat(), "fonte": "b3",
            })
    return registros, ignorados


def buscar_empresa(codigo: str, timeout: int = 20) -> Any:
    payload = base64.b64encode(json.dumps(
        {"issuingCompany": codigo, "language": "pt-br"}).encode()).decode()
    req = urllib.request.Request(
        URL.format(payload=payload), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def buscar_fundo(codigo: str, timeout: int = 20) -> Any:
    payload = base64.b64encode(json.dumps(
        {"identifierFund": codigo, "typeFund": 7}).encode()).decode()
    req = urllib.request.Request(
        URL_FUNDOS.format(payload=payload),
        headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def coletar(repo: Any, tickers: List[str], hoje: Optional[date] = None,
            buscar: Callable[[str], Any] = buscar_empresa,
            buscar_fii: Callable[[str], Any] = buscar_fundo) -> Dict[str, Any]:
    """Coleta e grava (idempotente) os anunciados de acoes e FIIs.

    Da mesma resposta grava tambem proventos_oficiais (passado e
    futuro que a fonte lista): e o que fecha a base de 12 meses do
    feedback do DSS para posicao sem recebimento local na janela.
    Falha de um emissor nao derruba os outros nem o scan que chama isto.
    """
    hoje = hoje or date.today()
    todos = [t.strip().upper() for t in tickers]
    gravados = 0
    encontrados = 0
    oficiais_gravados = 0
    oficiais_encontrados = 0
    falhas: List[str] = []
    for codigo in sorted({t[:4] for t in todos}):
        do_codigo = [t for t in todos if t.startswith(codigo)]
        # Sufixo 11 vai pelo endpoint de fundos; o resto, empresas.
        fonte = buscar_fii if any(t.endswith("11") for t in do_codigo) \
            else buscar
        try:
            payload = fonte(codigo)
        except Exception:
            falhas.append(codigo)
            cobertura.registrar(
                repo, "proventos_b3", codigo,
                f"falha_busca:{codigo}:{hoje.isoformat()}", "falha",
                motivo="falha_busca_emissor",
                detalhe="endpoint oficial da B3")
            continue
        historico, ignorados = _extrair_detalhado(
            payload, do_codigo, hoje=hoje, somente_futuros=False)
        for item in ignorados:
            cobertura.registrar(
                repo, "proventos_b3", item["emissor"], item["chave"],
                "ignorado", motivo=item["motivo"],
                detalhe=item["detalhe"])
        for r in historico:
            cobertura.registrar(
                repo, "proventos_b3", r["ticker"],
                ":".join([r["ticker"], r["tipo"],
                          str(r["valor_por_acao"]),
                          str(r["data_com"] or ""),
                          r["data_pagamento"]]),
                "extraido",
                detalhe=f"{r['tipo']} pag. {r['data_pagamento']}",
                registros=1)
        oficiais_encontrados += len(historico)
        for r in historico:
            if repo.registrar_provento_oficial(**r):
                oficiais_gravados += 1
            # Anunciado (alerta de pagamento) so o que ainda vai pagar.
            if r["data_pagamento"] >= hoje.isoformat():
                encontrados += 1
                if repo.registrar_provento_anunciado(**r):
                    gravados += 1
    return {"encontrados": encontrados, "gravados": gravados,
            "oficiais_encontrados": oficiais_encontrados,
            "oficiais_gravados": oficiais_gravados,
            "falhas": falhas}


if __name__ == "__main__":
    from barsi.adapters.history.budget_repository import BudgetRepository
    from barsi.config import settings

    repositorio = BudgetRepository(settings.sqlite_db_path)
    tickers_carteira = [p.ticker for p in repositorio.load_positions()]
    print(coletar(repositorio, tickers_carteira))
