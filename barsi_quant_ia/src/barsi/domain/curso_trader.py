"""Curso de operacao em licoes curtas dentro do simulador (treino).

Cada licao: conceito em linguagem simples, exemplo e exercicio
verificavel no replay com uma pergunta de conferencia. Sem promessa de
lucro e sem recomendacao de operacao real: o objetivo e entender o
mecanismo e o risco antes de qualquer dinheiro de verdade.
"""

from __future__ import annotations

from typing import Any, Dict, List

Licoes: List[Dict[str, Any]] = [
    {
        "id": "candle-timeframe",
        "titulo": "1. Candle e timeframe",
        "conceito": "Um candle resume um periodo: abertura, maxima, minima e fechamento. "
                    "Timeframe e o tamanho desse periodo: M5 sao 5 minutos, D1 e um dia. "
                    "No modo Historico B3 os candles sao diarios (D1), nao intradiarios.",
        "exemplo": "Candle verde fechou acima da abertura; o pavio mostra ate onde o preco foi e voltou.",
        "exercicio": "Crie uma sessao em Historico B3 e confirme o rotulo D1; depois avance 5 candles no replay.",
        "pergunta": "No modo Historico B3, cada candle representa o que?",
        "opcoes": ["5 minutos de pregao", "Um dia de pregao", "Uma semana de pregao"],
        "resposta": 1,
    },
    {
        "id": "book-spread",
        "titulo": "2. Book de ofertas e spread",
        "conceito": "O book lista ordens de compra (bid) e venda (ask) esperando. Spread e a "
                    "diferenca entre o melhor ask e o melhor bid: e o custo imediato de cruzar "
                    "o book com ordem a mercado.",
        "exemplo": "Bid 26,50 e ask 26,51: comprar a mercado paga 26,51 e vender na hora recebe 26,50.",
        "exercicio": "Olhe o DOM da sessao, anote best bid, best ask e o spread mostrado.",
        "pergunta": "Quem compra a mercado paga qual preco?",
        "opcoes": ["O best bid", "O best ask", "A media dos dois"],
        "resposta": 1,
    },
    {
        "id": "tipos-ordem",
        "titulo": "3. Tipos de ordem",
        "conceito": "Mercado executa ja no melhor preco do outro lado. Limitada espera seu preco "
                    "e pode nunca executar. Stop dispara quando o preco cruza o gatilho e vira "
                    "execucao, usado para sair de posicao que anda contra voce.",
        "exercicio": "Envie uma ordem limitada abaixo do preco atual e veja ela ficar pendente no DOM.",
        "exemplo": "Limitada de compra a 25,00 com preco a 26,50 so executa se cair ate 25,00.",
        "pergunta": "Ordem limitada garante o que?",
        "opcoes": ["Execucao imediata", "Preco maximo de compra, sem garantir execucao", "Lucro"],
        "resposta": 1,
    },
    {
        "id": "margem-alavancagem",
        "titulo": "4. Margem e alavancagem",
        "conceito": "Margem e a garantia. Alavancagem e operar maior que seu dinheiro: multiplica "
                    "ganho e perda na mesma proporcao, e a corretora liquida a posicao quando a "
                    "margem nao cobre mais a perda. Neste treino nao ha alavancagem: exposicao "
                    "maxima de 100% do patrimonio, liquidacao a 20%.",
        "exemplo": "R$ 1.000 com 5x controla R$ 5.000: cair 2% perde R$ 100, que e 10% do capital.",
        "exercicio": "Tente uma quantidade gigante e leia a recusa por margem do simulador.",
        "pergunta": "Com alavancagem de 5x, cair 2% perde quanto do capital?",
        "opcoes": ["2%", "5%", "10%"],
        "resposta": 2,
    },
    {
        "id": "stop-take",
        "titulo": "5. Stop loss e take profit",
        "conceito": "Stop loss e o preco de saida se der errado, definido antes de entrar. Take "
                    "profit e o alvo de saida no ganho. Se os dois forem atingidos no mesmo "
                    "candle, este simulador executa o stop primeiro, regra conservadora.",
        "exemplo": "Compra a 26,50, stop a 26,00 e alvo a 27,50: risco de 0,50 para buscar 1,00.",
        "exercicio": "Abra uma posicao pequena com stop e alvo e avance o replay ate um deles executar.",
        "pergunta": "Stop e alvo no mesmo candle, o que este simulador faz?",
        "opcoes": ["Executa o alvo", "Executa o stop primeiro", "Cancela os dois"],
        "resposta": 1,
    },
    {
        "id": "risco-operacao",
        "titulo": "6. Risco por operacao",
        "conceito": "Tamanho da posicao nasce do risco aceito, nao da vontade de ganhar. Regra "
                    "classica de treino: arriscar no maximo 1% do patrimonio por operacao. "
                    "Quantidade = risco em reais dividido pela distancia ate o stop.",
        "exemplo": "Patrimonio de R$ 100 mil, risco de 1% = R$ 1.000; stop a R$ 0,50 de distancia "
                   "permite 2.000 acoes.",
        "exercicio": "Calcule a quantidade para risco de 1% com stop a R$ 1,00 de distancia num patrimonio de R$ 50 mil.",
        "pergunta": "No exemplo do exercicio, qual a quantidade?",
        "opcoes": ["500 acoes", "5.000 acoes", "50.000 acoes"],
        "resposta": 0,
    },
    {
        "id": "custos-daytrade",
        "titulo": "7. Custos que comem o day trade",
        "conceito": "Cada operacao paga spread, emolumentos e imposto sobre o lucro do dia. "
                    "Girar muito transforma acerto pequeno em perda liquida: e por isso que a "
                    "maioria de quem faz day trade perde, mesmo acertando a direcao as vezes.",
        "exemplo": "Acertar 55% das vezes ganhando R$ 100 e perdendo R$ 100 ainda perde depois dos custos.",
        "exercicio": "Faca 5 operacoes rapidas no replay e compare P&L bruto com as taxas no diario.",
        "pergunta": "Por que girar muito machuca o resultado?",
        "opcoes": ["Porque o preco cai", "Spread e taxas sao pagos em toda operacao", "Porque o book fecha"],
        "resposta": 1,
    },
    {
        "id": "treino-vs-real",
        "titulo": "8. Treino nao e mercado real",
        "conceito": "Aqui o book e simulado, nao ha fila real, latencia, noticia de verdade nem "
                    "dinheiro em risco, e isso muda o comportamento. Lucro no treino nao prova "
                    "lucro fora dele. O simulador serve para aprender mecanismo e risco.",
        "exemplo": "No real, sua ordem limitada entra atras de milhares de outras no mesmo preco.",
        "exercicio": "Leia o estudo do book simulado nesta tela e ache a conclusao dele.",
        "pergunta": "Lucrar no simulador prova o que?",
        "opcoes": ["Que lucraria no real", "So que entendeu o mecanismo do treino", "Que deve operar maior"],
        "resposta": 1,
    },
]


def licoes_publicas() -> List[Dict[str, Any]]:
    """Licoes sem a resposta, para a tela."""
    return [{k: v for k, v in licao.items() if k != "resposta"} for licao in Licoes]


def conferir_resposta(licao_id: str, opcao: int) -> bool:
    for licao in Licoes:
        if licao["id"] == licao_id:
            return int(opcao) == int(licao["resposta"])
    raise KeyError("Licao nao encontrada")
