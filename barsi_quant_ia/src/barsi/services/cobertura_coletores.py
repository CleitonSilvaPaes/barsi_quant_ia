"""Relatorio de cobertura dos coletores de proventos.

Anuncio oficial em formato incomum falhava em silencio conservador:
nada era gravado e ninguem via o que foi visto, extraido ou ignorado,
nem por que. Cada coletor agora registra o desfecho de cada
documento/item (tabela cobertura_coletores, schema v11) e este modulo
monta o relatorio da tela: totais, por coletor, por emissor, motivos
de ignorado/falha e os ignorados recentes.

Registrar cobertura nunca derruba a coleta: se o registro falhar, a
coleta segue (o desfecho financeiro ja foi gravado ou isolado).
"""
from typing import Any, Dict, Optional

# Rotulo legivel de cada motivo gravado pelos coletores. Motivo novo
# sem rotulo aparece pelo codigo, nunca some do relatorio.
ROTULOS_MOTIVO = {
    "assunto_sem_provento": "assunto sem provento (fora do filtro)",
    "sem_url_download": "documento sem link de download",
    "falha_download_pdf": "falha ao baixar/ler o PDF oficial",
    "sem_tipo_provento": "sem tipo de provento no texto",
    "sem_valor_por_acao": "sem valor por acao no texto",
    "sem_data_com": "sem data-com no texto",
    "data_com_passada": "data-com ja passada (coletor B3 cobre)",
    "sem_registro_extraido": "formato nao reconhecido pelo extrator",
    "sem_codigo_cvm": "emissor sem codigo CVM na fonte",
    "falha_busca_emissor": "falha ao buscar o emissor na fonte",
    "falha_listagem_categoria": "falha ao listar a categoria na fonte",
    "isin_invalido": "ISIN invalido na fonte",
    "classe_nao_principal": "classe nao principal (recibo/outra classe)",
    "ticker_fora_da_carteira": "outra classe do emissor, fora da carteira",
    "sem_data_pagamento": "sem data de pagamento na fonte",
    "sem_valor": "sem valor na fonte",
    "tipo_desconhecido": "tipo de provento desconhecido na fonte",
    "pagamento_passado": "pagamento ja passado",
    "duplicado_na_fonte": "item duplicado na fonte",
}

ROTULOS_COLETOR = {
    "anuncios_oficiais": "Anuncios oficiais (CVM/B3)",
    "proventos_b3": "Proventos B3 (acoes e FIIs)",
}


def registrar(repo: Any, coletor: str, emissor: str, chave: str,
              status: str, motivo: Optional[str] = None,
              detalhe: Optional[str] = None, registros: int = 0) -> None:
    """Registra o desfecho sem nunca derrubar a coleta que chama."""
    metodo = getattr(repo, "registrar_cobertura_coletor", None)
    if metodo is None:
        return
    try:
        metodo(coletor, emissor, chave, status, motivo=motivo,
               detalhe=detalhe, registros=registros)
    except Exception:
        pass


def tocar(repo: Any, coletor: str, prefixo_chave: str) -> None:
    """Carimba revisita de documento ja processado, sem derrubar nada."""
    metodo = getattr(repo, "tocar_cobertura_coletor", None)
    if metodo is None:
        return
    try:
        metodo(coletor, prefixo_chave)
    except Exception:
        pass


def relatorio(repo: Any) -> Dict[str, Any]:
    """Relatorio da tela, com rotulos legiveis e sem URL/host/segredo."""
    dados = repo.cobertura_coletores()
    for linha in dados.get("por_coletor", []):
        linha["rotulo"] = ROTULOS_COLETOR.get(
            linha.get("coletor"), linha.get("coletor"))
    for linha in dados.get("por_emissor", []):
        linha["coletor_rotulo"] = ROTULOS_COLETOR.get(
            linha.get("coletor"), linha.get("coletor"))
    for colecao in ("motivos", "ignorados_recentes"):
        for linha in dados.get(colecao, []):
            linha["motivo_rotulo"] = ROTULOS_MOTIVO.get(
                linha.get("motivo"), linha.get("motivo"))
            linha["coletor_rotulo"] = ROTULOS_COLETOR.get(
                linha.get("coletor"), linha.get("coletor"))
    return dados
