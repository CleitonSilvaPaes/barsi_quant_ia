"""Data-com futuros de fonte oficial: avisos entregues a CVM via B3.

O coletor de proventos da B3 (proventos_b3) so lista o provento depois
que a data-com passa, entao ele garante o alerta de pagamento, nao o
aviso antes. O anuncio nasce antes: a companhia entrega Aviso aos
Acionistas / Fato Relevante / ata de Reuniao da Administracao a CVM,
e a B3 republica a lista no Plantao de Noticias (Informes por
Periodo), com link para o PDF oficial no RAD/CVM.

Medido em 2026-12-26 com anuncios reais da carteira: Sanepar anunciou
em 17/12 JCP com data-com 30/12 (13 dias de antecedencia), Cemig em
10/12 com data-com 22/12 (12 dias), Itau em 30/11 o cronograma mensal
de 2027 inteiro (data-base 30/12 em diante). O coletor lista os
documentos das ultimas semanas nas tres categorias, filtra pelas
companhias da carteira (codigo CVM vindo do endpoint de empresas
listadas), baixa o PDF oficial e extrai tipo, valor por acao,
data-com e pagamento com padroes conservadores: sem valor ou sem
data-com no texto, nada e gravado (ex.: fato relevante que so promete
o aviso futuro). So data-com de hoje em diante entra; o passado ja e
coberto pelo coletor da B3.

FIIs nao entram aqui: a deliberacao do rendimento cai no proprio dia
da data-com (fim do mes), sem anuncio oficial futuro com valor. Para
eles o alerta e a data-com esperada pelo calendario (domain/alertas).
"""
import base64
import hashlib
import io
import json
import re
import unicodedata
import urllib.parse
import urllib.request
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional

from barsi.domain.calendario_b3 import eh_dia_pregao
from barsi.services import cobertura_coletores as cobertura
from barsi.services.proventos_b3 import buscar_empresa

URL_INFORMES = ("https://sistemaswebb3-listados.b3.com.br/"
                "reportsPeriodProxy/ReportsPeriodCall/GetMaterialFacts/"
                "{payload}")
# Categorias IPE onde o anuncio de provento nasce.
CATEGORIAS = ("3", "4", "2")  # Aviso aos Acionistas, Fato Relevante,
# Reuniao da Administracao
JANELA_DIAS = 45
ASSUNTO_PROVENTO = re.compile(
    r"dividendo|juros sobre|jcp|provento|remuneracao|distribuicao")
MESES = {nome: i + 1 for i, nome in enumerate([
    "janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho",
    "agosto", "setembro", "outubro", "novembro", "dezembro"])}
DATA_NUM = r"(\d{1,2})[./](\d{1,2})[./](\d{4})"
DATA_EXT = r"(\d{1,2}) de (\w+) de (\d{4})"
VALOR = r"r\$\s*([\d.]+,\d+)"


def _plano(texto: str) -> str:
    """Texto em uma linha, sem espaco quebrando data (30/07/ 2027)."""
    plano = re.sub(r"\s+", " ", texto)
    return re.sub(r"(\d)\s*([/.])\s*(\d)", r"\1\2\3", plano)


def _sem_acento(texto: str) -> str:
    return unicodedata.normalize("NFKD", texto).encode(
        "ascii", "ignore").decode().lower()


def _data_num(m: "re.Match[str]") -> Optional[date]:
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def _data_ext(m: "re.Match[str]") -> Optional[date]:
    mes = MESES.get(_sem_acento(m.group(2)))
    if not mes:
        return None
    try:
        return date(int(m.group(3)), mes, int(m.group(1)))
    except ValueError:
        return None


def _valor(texto: str) -> float:
    return float(texto.replace(".", "").replace(",", "."))


def _tipo(texto_sem_acento: str) -> Optional[str]:
    if "juros sobre" in texto_sem_acento or " jcp" in texto_sem_acento:
        return "jcp"
    if "dividendo" in texto_sem_acento:
        return "dividendo"
    return None


def _valor_por_acao(texto: str, ticker: str) -> Optional[float]:
    """Valor bruto por acao da classe do ticker, quando o aviso traz."""
    plano = _plano(texto)
    sem = _sem_acento(plano)
    # Classes separadas: "R$ X por acao ordinaria e R$ Y por acao
    # preferencial" -- vale a classe do ticker (3=ON, 4=PN).
    classe = {"3": "ordinaria", "4": "preferencial"}.get(ticker[-1:])
    if classe:
        m = re.search(VALOR + r"\s*por acao " + classe, sem)
        if m:
            return _valor(m.group(1))
    # Invertido: "valor bruto por acao R$ X".
    m = re.search(r"por acao\s*" + VALOR, sem)
    if m:
        return _valor(m.group(1))
    # Generico: primeiro "R$ X por acao" que nao seja o valor liquido.
    for m in re.finditer(VALOR + r"\s*por acao", sem):
        antes = sem[max(0, m.start() - 40):m.start()]
        if "liquid" in antes:
            continue
        return _valor(m.group(1))
    return None


def _datas_com(texto: str) -> List[date]:
    plano = _plano(texto)
    sem = _sem_acento(plano)
    encontradas: List[date] = []
    padroes_num = [
        r"com-direitos.{0,20}?" + DATA_NUM,
        r"posicao acionaria de " + DATA_NUM,
        r"data-base.{0,20}?" + DATA_NUM,
        r"farao jus[^.]{0,120}?" + DATA_NUM,
    ]
    padroes_ext = [
        r"posicao acionaria de " + DATA_EXT,
        r"com-direitos.{0,20}?" + DATA_EXT,
        r"data-base.{0,20}?" + DATA_EXT,
    ]
    for padrao in padroes_num:
        for m in re.finditer(padrao, sem):
            d = _data_num(m)
            if d and d not in encontradas:
                encontradas.append(d)
    for padrao in padroes_ext:
        for m in re.finditer(padrao, sem):
            d = _data_ext(m)
            if d and d not in encontradas:
                encontradas.append(d)
    if not encontradas:
        # So a data ex: data-com e o pregao anterior.
        m = re.search(r"negociadas ex[^.]{0,60}?a partir de " + DATA_EXT, sem)
        if m:
            ex = _data_ext(m)
            if ex:
                dia = ex - timedelta(days=1)
                while not eh_dia_pregao(dia):
                    dia -= timedelta(days=1)
                encontradas.append(dia)
    return encontradas


def _pagamentos(texto: str) -> List[date]:
    plano = _plano(texto)
    sem = _sem_acento(plano)
    datas: List[date] = []
    # Parcelas: "primeira ate 30.06.2027 e segunda ate 30.12.2027"
    m = re.search(r"parcelas? iguais.{0,160}", sem)
    trecho = m.group(0) if m else ""
    if trecho:
        for dm in re.finditer(DATA_NUM, trecho):
            d = _data_num(dm)
            if d:
                datas.append(d)
        if datas:
            return datas
    for padrao in (r"data de pagamento\D{0,30}?" + DATA_NUM,
                   r"pagamento (?:em|para o dia|no dia) " + DATA_NUM,
                   r"sera pago em " + DATA_NUM):
        m = re.search(padrao, sem)
        if m:
            d = _data_num(m)
            if d:
                return [d]
    return datas


def extrair_proventos_anuncio(texto: str, ticker: str,
                              hoje: Optional[date] = None
                              ) -> List[Dict[str, Any]]:
    """Proventos com data-com futura extraidos do texto do aviso oficial.

    Conservador: sem tipo, valor por acao ou data-com no texto, nada
    sai. Cronograma em tabela (competencia, data-base, credito,
    pagamento) vira um registro por linha futura.
    """
    hoje = hoje or date.today()
    ticker = ticker.strip().upper()
    sem = _sem_acento(_plano(texto))
    tipo = _tipo(sem)
    valor = _valor_por_acao(texto, ticker)
    if tipo is None or valor is None or valor <= 0:
        return []

    # Tabela de cronograma: linhas "Mes dd/mm/aaaa dd/mm/aaaa dd/mm/aaaa"
    linhas = []
    for m in re.finditer(
            r"(?:janeiro|fevereiro|marco|abril|maio|junho|julho|agosto|"
            r"setembro|outubro|novembro|dezembro)\s+" + DATA_NUM +
            r"\s+" + DATA_NUM + r"\s+" + DATA_NUM, sem):
        datas = [date(int(m.group(i + 2)), int(m.group(i + 1)),
                      int(m.group(i))) for i in (1, 4, 7)]
        linhas.append(datas)
    registros: List[Dict[str, Any]] = []
    if len(linhas) >= 3:
        for data_com, _credito, pagamento in linhas:
            if data_com >= hoje:
                registros.append({
                    "ticker": ticker, "tipo": tipo,
                    "valor_por_acao": valor,
                    "data_com": data_com.isoformat(),
                    "data_pagamento": pagamento.isoformat(),
                    "fonte": "cvm_b3"})
        return registros

    pagamentos = _pagamentos(texto)
    for data_com in _datas_com(texto):
        if data_com < hoje:
            continue
        if len(pagamentos) > 1:
            # Parcelas iguais do mesmo provento: metade em cada data,
            # igual ao que o coletor da B3 grava depois.
            for pagamento in pagamentos:
                registros.append({
                    "ticker": ticker, "tipo": tipo,
                    "valor_por_acao": valor / len(pagamentos),
                    "data_com": data_com.isoformat(),
                    "data_pagamento": pagamento.isoformat(),
                    "fonte": "cvm_b3"})
        else:
            registros.append({
                "ticker": ticker, "tipo": tipo, "valor_por_acao": valor,
                "data_com": data_com.isoformat(),
                "data_pagamento": (pagamentos[0].isoformat()
                                   if pagamentos else None),
                "fonte": "cvm_b3"})
    return registros


def diagnosticar_motivo_sem_extracao(texto: str, ticker: str,
                                     hoje: Optional[date] = None) -> str:
    """Por que o extrator conservador nao tirou registro deste aviso.

    So diagnostico para o relatorio de cobertura: nao afrouxa a
    extracao. Formato incomum vira motivo visivel em vez de silencio.
    """
    hoje = hoje or date.today()
    sem = _sem_acento(_plano(texto))
    if _tipo(sem) is None:
        return "sem_tipo_provento"
    valor = _valor_por_acao(texto, ticker)
    if valor is None or valor <= 0:
        return "sem_valor_por_acao"
    datas = _datas_com(texto)
    if not datas:
        # Cronograma em tabela sem linha futura tambem cai aqui se as
        # datas da tabela ja passaram: distingue pelo padrao da linha.
        if re.search(r"(?:janeiro|fevereiro|marco|abril|maio|junho|"
                     r"julho|agosto|setembro|outubro|novembro|dezembro)"
                     r"\s+" + DATA_NUM, sem):
            return "data_com_passada"
        return "sem_data_com"
    if all(d < hoje for d in datas):
        return "data_com_passada"
    return "sem_registro_extraido"


def buscar_informes(categoria: str, inicio: date, fim: date,
                    timeout: int = 30) -> List[Dict[str, Any]]:
    payload = base64.b64encode(json.dumps({
        "language": "pt-br", "dateInitial": inicio.isoformat(),
        "dateFinal": fim.isoformat(), "pageNumber": 1, "pageSize": 2000,
        "category": categoria}).encode()).decode()
    req = urllib.request.Request(
        URL_INFORMES.format(payload=payload),
        headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        dados = json.load(resp)
    return dados.get("results") or []


def _url_pdf_oficial(url: str) -> bool:
    # A URL vem da resposta da listagem: sem trava, resposta adulterada
    # faria a caixa buscar endereco interno (SSRF). So https oficial.
    try:
        partes = urllib.parse.urlparse(url)
    except ValueError:
        return False
    host = (partes.hostname or "").lower()
    return (partes.scheme == "https" and (
        host == "rad.cvm.gov.br" or host.endswith(".cvm.gov.br")
        or host == "b3.com.br" or host.endswith(".b3.com.br")))


class _RedirectOficial(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _url_pdf_oficial(newurl):
            raise ValueError("redirect para host nao oficial")
        return super().redirect_request(
            req, fp, code, msg, headers, newurl)


def baixar_texto_pdf(url: str, timeout: int = 30) -> str:
    # O link da lista aponta para o ENET antigo; o download vivo e o
    # ENETWEB (o antigo devolve a pagina de consulta, nao o PDF).
    url = url.replace("/ENET/", "/ENETWEB/")
    if not _url_pdf_oficial(url):
        raise ValueError("url de PDF fora dos hosts oficiais CVM/B3")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    opener = urllib.request.build_opener(_RedirectOficial)
    with opener.open(req, timeout=timeout) as resp:
        bruto = resp.read(5_000_001)
    if len(bruto) > 5_000_000:
        raise ValueError("PDF acima de 5 MB")
    if not bruto.startswith(b"%PDF"):
        raise ValueError("resposta nao e PDF")
    from pypdf import PdfReader
    leitor = PdfReader(io.BytesIO(bruto))
    return "\n".join(pagina.extract_text() or "" for pagina in leitor.pages)


def coletar_anuncios(repo: Any, tickers: List[str],
                     hoje: Optional[date] = None,
                     buscar: Callable[..., List[Dict[str, Any]]] =
                     buscar_informes,
                     baixar: Callable[[str], str] = baixar_texto_pdf,
                     codigo_cvm: Optional[Callable[[str], Optional[str]]] =
                     None) -> Dict[str, Any]:
    """Coleta anuncios oficiais futuros das acoes da carteira.

    Falha de categoria, companhia ou documento nao derruba os outros
    nem o scan que chama isto. Cada documento de emissor da carteira
    registra o desfecho na cobertura (extraido/ignorado/falha com
    motivo): formato incomum deixa de falhar em silencio.
    """
    hoje = hoje or date.today()
    acoes = [t.strip().upper() for t in tickers
             if not t.strip().upper().endswith("11")]
    por_codigo: Dict[str, List[str]] = {}
    falhas: List[str] = []
    ignorados = 0
    for codigo in sorted({t[:4] for t in acoes}):
        try:
            if codigo_cvm is not None:
                cvm = codigo_cvm(codigo)
            else:
                payload = buscar_empresa(codigo)
                empresa = payload[0] if isinstance(payload, list) else payload
                cvm = str(empresa.get("codeCVM") or "").zfill(6)
        except Exception:
            falhas.append(codigo)
            cobertura.registrar(
                repo, "anuncios_oficiais", codigo,
                f"falha_busca:{codigo}:{hoje.isoformat()}", "falha",
                motivo="falha_busca_emissor",
                detalhe="codigo CVM do emissor")
            continue
        if cvm and cvm.strip("0"):
            por_codigo.setdefault(cvm.zfill(6), []).extend(
                t for t in acoes if t.startswith(codigo))
        else:
            ignorados += 1
            cobertura.registrar(
                repo, "anuncios_oficiais", codigo,
                f"sem_codigo_cvm:{codigo}", "ignorado",
                motivo="sem_codigo_cvm",
                detalhe="emissor fora do filtro por codigo CVM")

    documentos = 0
    encontrados = 0
    gravados = 0
    chaves_na_coleta = set()
    inicio = hoje - timedelta(days=JANELA_DIAS)
    for categoria in CATEGORIAS:
        try:
            informes = buscar(categoria, inicio, hoje)
        except Exception:
            falhas.append(f"categoria{categoria}")
            cobertura.registrar(
                repo, "anuncios_oficiais", "B3",
                f"falha_categoria:{categoria}:{hoje.isoformat()}",
                "falha", motivo="falha_listagem_categoria",
                detalhe=f"categoria {categoria} do Plantao de Noticias")
            continue
        for informe in informes:
            companhia = informe.get("company") or {}
            cvm = str(companhia.get("codeCVM") or "").zfill(6)
            tickers_cia = por_codigo.get(cvm)
            if not tickers_cia:
                continue
            assunto_bruto = str(informe.get("subject") or "")
            assunto = _sem_acento(assunto_bruto)
            url = informe.get("urlDownload") or ""
            m = re.search(r"numProtocolo=(\d+)", url)
            if m:
                protocolo = m.group(1)
            elif url:
                protocolo = url
            else:
                protocolo = "sem-url:" + hashlib.sha1(
                    (cvm + "|" + assunto_bruto).encode()).hexdigest()[:16]
            # Mesmo documento listado em mais de uma categoria conta
            # uma vez nesta coleta (a cobertura ja e idempotente).
            if protocolo in chaves_na_coleta:
                continue
            chaves_na_coleta.add(protocolo)
            if not ASSUNTO_PROVENTO.search(assunto):
                for ticker in tickers_cia:
                    ignorados += 1
                    cobertura.registrar(
                        repo, "anuncios_oficiais", ticker,
                        f"{protocolo}:{ticker}", "ignorado",
                        motivo="assunto_sem_provento",
                        detalhe=assunto_bruto)
                continue
            if not url:
                for ticker in tickers_cia:
                    ignorados += 1
                    cobertura.registrar(
                        repo, "anuncios_oficiais", ticker,
                        f"{protocolo}:{ticker}", "ignorado",
                        motivo="sem_url_download", detalhe=assunto_bruto)
                continue
            if repo.anuncio_oficial_visto(protocolo):
                cobertura.tocar(
                    repo, "anuncios_oficiais", f"{protocolo}:")
                continue
            documentos += 1
            try:
                texto = baixar(url)
            except Exception:
                falhas.append(cvm)
                for ticker in tickers_cia:
                    ignorados += 1
                    cobertura.registrar(
                        repo, "anuncios_oficiais", ticker,
                        f"{protocolo}:{ticker}", "falha",
                        motivo="falha_download_pdf",
                        detalhe=assunto_bruto)
                continue
            repo.registrar_anuncio_oficial_visto(
                protocolo, tickers_cia[0])
            for ticker in tickers_cia:
                registros = extrair_proventos_anuncio(texto, ticker, hoje)
                if registros:
                    cobertura.registrar(
                        repo, "anuncios_oficiais", ticker,
                        f"{protocolo}:{ticker}", "extraido",
                        detalhe=assunto_bruto,
                        registros=len(registros))
                else:
                    ignorados += 1
                    cobertura.registrar(
                        repo, "anuncios_oficiais", ticker,
                        f"{protocolo}:{ticker}", "ignorado",
                        motivo=diagnosticar_motivo_sem_extracao(
                            texto, ticker, hoje),
                        detalhe=assunto_bruto)
                for registro in registros:
                    encontrados += 1
                    if repo.registrar_provento_anunciado(**registro):
                        gravados += 1
    return {"documentos": documentos, "encontrados": encontrados,
            "gravados": gravados, "ignorados": ignorados,
            "falhas": falhas}
