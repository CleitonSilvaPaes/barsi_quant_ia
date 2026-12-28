"""Domínio puro do Simulador de Treino de Trader (estilo MetaTrader 5).

Sem I/O de rede ou banco de dados. Gera candles sintéticos realistas,
calcula EMAs, sintetiza Book de Ofertas (DOM) e Times & Trades, e simula
matching de ordens (Market, Limit, Stop) com SL/TP, taxas B3 e estatísticas.
"""

from __future__ import annotations

import math
import random
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

TAXA_B3_PCT = 0.0003  # 0,03% de emolumentos/liquidação por ponta
# Margem do treino: sem alavancagem. A exposição (|qtd| x preço) não pode
# passar do patrimônio líquido, e a posição é liquidada quando o patrimônio
# cai a 20% da exposição (margem de manutenção), como numa corretora.
MARGEM_MANUTENCAO_PCT = 0.20

TIMEFRAME_MINUTOS: Dict[str, int] = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "D1": 1440,
}

PRECOS_REFERENCIA: Dict[str, float] = {
    "BBAS3": 26.50,
    "PETR4": 36.80,
    "VALE3": 61.20,
    "ITUB4": 34.40,
    "TAEE11": 35.10,
    "SAPR4": 5.85,
    "BBSE3": 35.90,
    "WINFUT": 128500.0,
    "WDOFUT": 5.750,
}


def obter_tick_size(ticker: str) -> float:
    """Retorna o tamanho mínimo de variação de preço (tick) do ativo."""
    t = (ticker or "").strip().upper()
    if t.startswith("WIN"):
        return 5.0
    if t.startswith("WDO"):
        return 0.5
    return 0.01


def _casas_decimais(tick_size: float) -> int:
    if tick_size >= 1.0:
        return 0
    s = f"{tick_size:.6f}".rstrip("0")
    return len(s.split(".")[1]) if "." in s else 0


def arredondar_tick(preco: float, tick_size: float) -> float:
    """Arredonda o preço para o múltiplo válido mais próximo de tick_size."""
    if tick_size <= 0:
        return round(float(preco), 2)
    passos = round(float(preco) / tick_size)
    return round(passos * tick_size, _casas_decimais(tick_size))


def gerar_candles_sinteticos(
    ticker: str,
    timeframe: str = "M5",
    qtd: int = 180,
    preco_inicial: Optional[float] = None,
    seed: Optional[int] = None,
    dt_inicio: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Gera série determinística de candles OHLCV com alternância de regimes."""
    t = (ticker or "BBAS3").strip().upper()
    tf = (timeframe or "M5").strip().upper()
    minutos = TIMEFRAME_MINUTOS.get(tf, 5)
    tick = obter_tick_size(t)
    qtd = max(40, min(int(qtd), 1000))

    if seed is None:
        seed = random.SystemRandom().randint(1, 2**31 - 1)
    rng = random.Random(seed)

    base_inicial = (
        float(preco_inicial)
        if preco_inicial and preco_inicial > 0
        else PRECOS_REFERENCIA.get(t, 30.0)
    )
    preco = max(tick * 10, arredondar_tick(base_inicial, tick))

    # Volatilidade típica por candle escalada pelo timeframe
    escala_tf = math.sqrt(minutos / 5.0)
    vol_base = 0.0022 * min(escala_tf, 4.0)
    if t.startswith("WIN"):
        vol_base *= 0.85
    elif t.startswith("WDO"):
        vol_base *= 0.65

    if dt_inicio is None:
        dt_inicio = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
        if tf == "D1":
            dt_inicio = datetime(2026, 1, 2, 18, 0, tzinfo=timezone.utc)

    candles: List[Dict[str, Any]] = []
    regime_drift = 0.0
    regime_vol_mult = 1.0
    regime_restante = 0

    for i in range(qtd):
        if regime_restante <= 0:
            regime = rng.choice(["alta", "baixa", "lateral", "volatil"])
            regime_restante = rng.randint(14, 34)
            if regime == "alta":
                regime_drift = vol_base * 0.35
                regime_vol_mult = 1.0
            elif regime == "baixa":
                regime_drift = -vol_base * 0.35
                regime_vol_mult = 1.0
            elif regime == "lateral":
                regime_drift = 0.0
                regime_vol_mult = 0.7
            else:
                regime_drift = rng.choice([-1.0, 1.0]) * vol_base * 0.25
                regime_vol_mult = 1.85
        regime_restante -= 1

        open_p = preco
        sigma = vol_base * regime_vol_mult
        choque = rng.gauss(regime_drift, sigma)
        close_p = max(tick * 5, arredondar_tick(open_p * (1.0 + choque), tick))

        # Pavios proporcionais à volatilidade do candle
        corpo = abs(close_p - open_p)
        pavio_sup = max(tick * rng.randint(1, 3), arredondar_tick(abs(rng.gauss(0, open_p * sigma * 0.65)) + corpo * 0.15, tick))
        pavio_inf = max(tick * rng.randint(1, 3), arredondar_tick(abs(rng.gauss(0, open_p * sigma * 0.65)) + corpo * 0.15, tick))

        high_p = arredondar_tick(max(open_p, close_p) + pavio_sup, tick)
        low_p = max(tick * 2, arredondar_tick(min(open_p, close_p) - pavio_inf, tick))
        if high_p < max(open_p, close_p):
            high_p = max(open_p, close_p)
        if low_p > min(open_p, close_p):
            low_p = min(open_p, close_p)

        dt_bar = dt_inicio + timedelta(minutes=i * minutos)
        label = dt_bar.strftime("%d/%m") if tf == "D1" else dt_bar.strftime("%d/%m %H:%M")

        amp_rel = (high_p - low_p) / max(open_p, tick)
        vol_base_lotes = 400 if not t.startswith("WIN") else 1200
        volume = max(100, int(vol_base_lotes * (1.0 + amp_rel * 85.0) * rng.uniform(0.6, 1.8)))
        volume = (volume // 100) * 100 if volume >= 100 else 100

        candles.append({
            "ts": int(dt_bar.timestamp()),
            "label": label,
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "volume": volume,
        })
        preco = close_p

    return candles


def calcular_ema(valores: Sequence[float], periodo: int) -> List[Optional[float]]:
    """Calcula média móvel exponencial (EMA) alinhada à série de entrada."""
    n = len(valores)
    if periodo <= 0 or n == 0:
        return [None] * n
    resultado: List[Optional[float]] = [None] * n
    if n < periodo:
        return resultado
    k = 2.0 / (periodo + 1.0)
    sma_ini = sum(float(v) for v in valores[:periodo]) / periodo
    ema = sma_ini
    resultado[periodo - 1] = round(ema, 4)
    for i in range(periodo, n):
        ema = (float(valores[i]) - ema) * k + ema
        resultado[i] = round(ema, 4)
    return resultado


def gerar_book_ofertas(
    candle: Dict[str, Any],
    tick_size: float = 0.01,
    niveis: int = 8,
    seed: int = 42,
    ordens_pendentes: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Sintetiza Book de Ofertas (DOM Level 2) e Times & Trades para o candle atual."""
    tick = tick_size if tick_size > 0 else 0.01
    niveis = max(3, min(int(niveis), 20))
    rng = random.Random(int(seed) + int(candle.get("ts", 0)))

    close_p = arredondar_tick(float(candle["close"]), tick)
    open_p = float(candle["open"])
    high_p = float(candle["high"])
    low_p = float(candle["low"])
    vies = 1.0 if close_p >= open_p else -1.0

    # Spread mínimo de 1 tick garantindo best_bid < best_ask
    best_bid = max(tick, arredondar_tick(close_p - (tick if rng.random() < 0.55 else 0.0), tick))
    best_ask = arredondar_tick(best_bid + tick, tick)
    if best_ask <= best_bid:
        best_ask = arredondar_tick(best_bid + tick, tick)

    # Mapeia preços com ordens pendentes do usuário para destaque visual no DOM
    precos_minha_ordem = set()
    for o in ordens_pendentes or []:
        if o.get("status", "pendente") == "pendente" and o.get("preco_gatilho") is not None:
            precos_minha_ordem.add(arredondar_tick(float(o["preco_gatilho"]), tick))

    bids_raw: List[Dict[str, Any]] = []
    asks_raw: List[Dict[str, Any]] = []
    soma_bid = 0
    soma_ask = 0

    for i in range(niveis):
        p_bid = max(tick, arredondar_tick(best_bid - i * tick, tick))
        p_ask = arredondar_tick(best_ask + i * tick, tick)
        mult_bid = 1.25 if vies > 0 else 0.85
        mult_ask = 0.85 if vies > 0 else 1.25
        # Profundidade tende a aumentar levemente nos níveis intermediários
        prof = 1.0 + 0.18 * i
        q_bid = max(100, int(rng.randint(2, 18) * 100 * mult_bid * prof))
        q_ask = max(100, int(rng.randint(2, 18) * 100 * mult_ask * prof))
        q_bid = (q_bid // 100) * 100
        q_ask = (q_ask // 100) * 100
        soma_bid += q_bid
        soma_ask += q_ask

        bids_raw.append({
            "preco": p_bid,
            "quantidade": q_bid,
            "ordens": rng.randint(1, 14),
            "pct_bar": 0.0,
            "minha_ordem": p_bid in precos_minha_ordem,
        })
        asks_raw.append({
            "preco": p_ask,
            "quantidade": q_ask,
            "ordens": rng.randint(1, 14),
            "pct_bar": 0.0,
            "minha_ordem": p_ask in precos_minha_ordem,
        })

    # Ordenação canônica: bids decrescente, asks crescente
    bids_raw.sort(key=lambda x: x["preco"], reverse=True)
    asks_raw.sort(key=lambda x: x["preco"])

    max_qty = max(
        [n["quantidade"] for n in bids_raw] + [n["quantidade"] for n in asks_raw] + [1]
    )
    for item in bids_raw:
        item["pct_bar"] = round(item["quantidade"] / max_qty * 100.0, 1)
    for item in asks_raw:
        item["pct_bar"] = round(item["quantidade"] / max_qty * 100.0, 1)

    total_vol_book = soma_bid + soma_ask
    imbalance = round((soma_bid - soma_ask) / total_vol_book, 4) if total_vol_book > 0 else 0.0
    spread = round(best_ask - best_bid, _casas_decimais(tick))

    # Times & Trades: 12 negócios coerentes com [low, high]
    negocios: List[Dict[str, Any]] = []
    dt_base = datetime.fromtimestamp(int(candle.get("ts", 0)), tz=timezone.utc)
    for i in range(12):
        dt_t = dt_base + timedelta(seconds=i * 15)
        if i == 11:
            p_neg = close_p
        else:
            p_rand = rng.uniform(low_p, high_p) if high_p > low_p else close_p
            p_neg = arredondar_tick(p_rand, tick)
        prob_compra = 0.62 if vies > 0 else 0.38
        agressor = "COMPRADOR" if rng.random() < prob_compra else "VENDEDOR"
        qtd_neg = rng.randint(1, 15) * 100
        negocios.append({
            "hora": dt_t.strftime("%H:%M:%S"),
            "preco": p_neg,
            "quantidade": qtd_neg,
            "agressor": agressor,
        })
    negocios.reverse()  # Mais recente no topo

    return {
        "bids": bids_raw,
        "asks": asks_raw,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "spread": spread,
        "imbalance": imbalance,
        "negocios": negocios,
    }


def novo_estado_inicial(saldo_inicial: float) -> Dict[str, Any]:
    """Cria estrutura de estado em memória de uma nova sessão de treino."""
    saldo = round(float(saldo_inicial), 2)
    return {
        "saldo_inicial": saldo,
        "saldo_atual": saldo,
        "pico_patrimonio": saldo,
        "drawdown_max_pct": 0.0,
        "posicao": {
            "quantidade": 0,  # >0 Long, <0 Short
            "preco_medio": 0.0,
            "stop_loss": None,
            "take_profit": None,
            "aberto_em": None,
            "pnl_aberto": 0.0,
        },
        "ordens_pendentes": [],
    }


class TraderSimEngine:
    """Motor determinístico de execução simulada (sem ordens reais)."""

    TAXA_B3_PCT = TAXA_B3_PCT

    @staticmethod
    def _calcular_taxa(preco: float, quantidade: int) -> float:
        return round(abs(float(preco) * int(quantidade)) * TAXA_B3_PCT, 2)

    @classmethod
    def _patrimonio_em(cls, estado: Dict[str, Any], preco: float) -> float:
        pos = estado["posicao"]
        qtd = int(pos.get("quantidade", 0))
        pm = float(pos.get("preco_medio", 0.0))
        if qtd > 0:
            pnl = (float(preco) - pm) * qtd
        elif qtd < 0:
            pnl = (pm - float(preco)) * abs(qtd)
        else:
            pnl = 0.0
        return round(float(estado["saldo_atual"]) + pnl, 2)

    @classmethod
    def validar_margem(cls, estado: Dict[str, Any], lado: str, quantidade: int, preco: float) -> None:
        """Recusa ordem que abriria/aumentaria exposição além do patrimônio.

        Fechar ou reduzir posição é sempre permitido, mesmo sem margem.
        """
        signed = int(quantidade) if lado.strip().upper() == "BUY" else -int(quantidade)
        qtd_atual = int(estado["posicao"].get("quantidade", 0))
        projetada = qtd_atual + signed
        if abs(projetada) <= abs(qtd_atual):
            return
        patrimonio = cls._patrimonio_em(estado, preco)
        exposicao = round(abs(projetada) * float(preco), 2)
        if exposicao > patrimonio:
            raise ValueError(
                f"Margem insuficiente: exposição de R$ {exposicao:,.2f} maior que o "
                f"patrimônio de R$ {patrimonio:,.2f} (sem alavancagem no treino). "
                "Reduza a quantidade."
            )

    @classmethod
    def _preco_liquidacao(cls, estado: Dict[str, Any]) -> Optional[float]:
        """Preço em que o patrimônio atinge a margem de manutenção, se houver."""
        pos = estado["posicao"]
        qtd = int(pos.get("quantidade", 0))
        if qtd == 0:
            return None
        pm = float(pos.get("preco_medio", 0.0))
        saldo = float(estado["saldo_atual"])
        m = MARGEM_MANUTENCAO_PCT
        if qtd > 0:
            # saldo + (p - pm)*q = m*p*q  ->  p = (pm*q - saldo) / ((1-m)*q)
            p = (pm * qtd - saldo) / ((1.0 - m) * qtd)
            return p if p > 0 else None
        q = abs(qtd)
        # saldo + (pm - p)*q = m*p*q  ->  p = (saldo + pm*q) / ((1+m)*q)
        return (saldo + pm * q) / ((1.0 + m) * q)

    @staticmethod
    def _atualizar_metricas_patrimonio(estado: Dict[str, Any], preco_marcacao: float) -> None:
        pos = estado["posicao"]
        qtd = int(pos.get("quantidade", 0))
        pm = float(pos.get("preco_medio", 0.0))
        if qtd > 0:
            pnl_aberto = (float(preco_marcacao) - pm) * qtd
        elif qtd < 0:
            pnl_aberto = (pm - float(preco_marcacao)) * abs(qtd)
        else:
            pnl_aberto = 0.0
        pos["pnl_aberto"] = round(pnl_aberto, 2)

        patrimonio = round(float(estado["saldo_atual"]) + pnl_aberto, 2)
        estado["patrimonio_liquido"] = patrimonio
        if patrimonio > float(estado.get("pico_patrimonio", 0.0)):
            estado["pico_patrimonio"] = patrimonio
        pico = float(estado.get("pico_patrimonio", patrimonio))
        if pico > 0:
            dd = ((pico - patrimonio) / pico) * 100.0
            if dd > float(estado.get("drawdown_max_pct", 0.0)):
                estado["drawdown_max_pct"] = round(dd, 4)

    @classmethod
    def _aplicar_execucao(
        cls,
        estado: Dict[str, Any],
        lado: str,
        quantidade: int,
        preco_exec: float,
        timestamp_label: str,
        motivo_saida: str = "manual",
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        ticker: str = "",
    ) -> List[Dict[str, Any]]:
        """Aplica uma execução de compra/venda na posição, retornando trades fechados."""
        lado_up = lado.strip().upper()
        qtd_exec = int(quantidade)
        if lado_up not in ("BUY", "SELL") or qtd_exec <= 0:
            raise ValueError("Lado deve ser BUY/SELL e quantidade > 0.")

        signed = qtd_exec if lado_up == "BUY" else -qtd_exec
        pos = estado["posicao"]
        qtd_atual = int(pos.get("quantidade", 0))
        pm_atual = float(pos.get("preco_medio", 0.0))
        trades_fechados: List[Dict[str, Any]] = []

        if qtd_atual == 0:
            taxa = cls._calcular_taxa(preco_exec, qtd_exec)
            estado["saldo_atual"] = round(float(estado["saldo_atual"]) - taxa, 2)
            pos["quantidade"] = signed
            pos["preco_medio"] = float(preco_exec)
            pos["stop_loss"] = float(stop_loss) if stop_loss is not None else None
            pos["take_profit"] = float(take_profit) if take_profit is not None else None
            pos["aberto_em"] = timestamp_label
        elif (qtd_atual > 0 and signed > 0) or (qtd_atual < 0 and signed < 0):
            # Aumento de posição: recalcula preço médio ponderado
            taxa = cls._calcular_taxa(preco_exec, qtd_exec)
            estado["saldo_atual"] = round(float(estado["saldo_atual"]) - taxa, 2)
            nova_qtd = qtd_atual + signed
            pos["preco_medio"] = round(
                (abs(qtd_atual) * pm_atual + qtd_exec * float(preco_exec)) / abs(nova_qtd),
                4,
            )
            pos["quantidade"] = nova_qtd
            if stop_loss is not None:
                pos["stop_loss"] = float(stop_loss)
            if take_profit is not None:
                pos["take_profit"] = float(take_profit)
        else:
            # Redução parcial, zeragem ou reversão
            qtd_fechada = min(abs(qtd_atual), qtd_exec)
            qtd_sobra = qtd_exec - qtd_fechada
            lado_pos = "LONG" if qtd_atual > 0 else "SHORT"
            if qtd_atual > 0:
                pnl_bruto = (float(preco_exec) - pm_atual) * qtd_fechada
            else:
                pnl_bruto = (pm_atual - float(preco_exec)) * qtd_fechada

            taxa_saida = cls._calcular_taxa(preco_exec, qtd_fechada)
            taxa_entrada_prop = cls._calcular_taxa(pm_atual, qtd_fechada)
            taxas_totais = round(taxa_entrada_prop + taxa_saida, 2)
            # Saldo já havia descontado a taxa de entrada na abertura; desconta aqui apenas a saída
            pnl_liquido_saldo = round(pnl_bruto - taxa_saida, 2)
            pnl_liquido_trade = round(pnl_bruto - taxas_totais, 2)
            estado["saldo_atual"] = round(float(estado["saldo_atual"]) + pnl_liquido_saldo, 2)

            trades_fechados.append({
                "ticker": ticker,
                "lado": lado_pos,
                "quantidade": qtd_fechada,
                "preco_entrada": round(pm_atual, 4),
                "preco_saida": round(float(preco_exec), 4),
                "pnl_bruto": round(pnl_bruto, 2),
                "taxas": taxas_totais,
                "pnl_liquido": pnl_liquido_trade,
                "motivo_saida": motivo_saida,
                "aberto_em": pos.get("aberto_em") or timestamp_label,
                "fechado_em": timestamp_label,
            })

            if qtd_sobra == 0:
                novo_saldo_qtd = qtd_atual + signed
                if novo_saldo_qtd == 0:
                    pos["quantidade"] = 0
                    pos["preco_medio"] = 0.0
                    pos["stop_loss"] = None
                    pos["take_profit"] = None
                    pos["aberto_em"] = None
                else:
                    pos["quantidade"] = novo_saldo_qtd
            else:
                # Reversão de mão
                taxa_nova_abertura = cls._calcular_taxa(preco_exec, qtd_sobra)
                estado["saldo_atual"] = round(float(estado["saldo_atual"]) - taxa_nova_abertura, 2)
                pos["quantidade"] = qtd_sobra if signed > 0 else -qtd_sobra
                pos["preco_medio"] = float(preco_exec)
                pos["stop_loss"] = float(stop_loss) if stop_loss is not None else None
                pos["take_profit"] = float(take_profit) if take_profit is not None else None
                pos["aberto_em"] = timestamp_label

        cls._atualizar_metricas_patrimonio(estado, float(preco_exec))
        return trades_fechados

    @classmethod
    def executar_ordem_mercado(
        cls,
        estado: Dict[str, Any],
        lado: str,
        quantidade: int,
        book: Dict[str, Any],
        candle: Dict[str, Any],
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        ticker: str = "",
    ) -> List[Dict[str, Any]]:
        """Executa ordem MARKET imediatamente no best_ask (BUY) ou best_bid (SELL)."""
        lado_up = lado.strip().upper()
        if lado_up == "BUY":
            preco_exec = float(book.get("best_ask") or candle["close"])
        elif lado_up == "SELL":
            preco_exec = float(book.get("best_bid") or candle["close"])
        else:
            raise ValueError("Lado inválido. Use BUY ou SELL.")
        cls.validar_margem(estado, lado_up, int(quantidade), preco_exec)

        trades = cls._aplicar_execucao(
            estado=estado,
            lado=lado_up,
            quantidade=quantidade,
            preco_exec=preco_exec,
            timestamp_label=str(candle.get("label", "")),
            motivo_saida="mercado",
            stop_loss=stop_loss,
            take_profit=take_profit,
            ticker=ticker,
        )
        cls._atualizar_metricas_patrimonio(estado, float(candle["close"]))
        return trades

    @classmethod
    def registrar_ordem_pendente(
        cls,
        estado: Dict[str, Any],
        lado: str,
        tipo: str,
        quantidade: int,
        preco_gatilho: float,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        criado_em: str = "",
    ) -> Dict[str, Any]:
        """Registra ordem LIMIT ou STOP na fila pendente da sessão."""
        lado_up = lado.strip().upper()
        tipo_up = tipo.strip().upper()
        if lado_up not in ("BUY", "SELL"):
            raise ValueError("Lado inválido. Use BUY ou SELL.")
        if tipo_up not in ("LIMIT", "STOP"):
            raise ValueError("Tipo pendente inválido. Use LIMIT ou STOP.")
        if int(quantidade) <= 0:
            raise ValueError("Quantidade deve ser maior que zero.")
        if preco_gatilho is None or float(preco_gatilho) <= 0:
            raise ValueError("Preço gatilho deve ser maior que zero.")
        cls.validar_margem(estado, lado_up, int(quantidade), float(preco_gatilho))

        ordem = {
            "id": uuid.uuid4().hex[:10],
            "lado": lado_up,
            "tipo": tipo_up,
            "quantidade": int(quantidade),
            "preco_gatilho": round(float(preco_gatilho), 4),
            "stop_loss": float(stop_loss) if stop_loss is not None else None,
            "take_profit": float(take_profit) if take_profit is not None else None,
            "status": "pendente",
            "criado_em": criado_em,
        }
        estado.setdefault("ordens_pendentes", []).append(ordem)
        return ordem

    @classmethod
    def processar_candle(
        cls,
        estado: Dict[str, Any],
        candle: Dict[str, Any],
        book: Optional[Dict[str, Any]] = None,
        ticker: str = "",
    ) -> List[Dict[str, Any]]:
        """Processa gatilhos de ordens pendentes e SL/TP para um candle.

        Regra conservadora: se Stop Loss e Take Profit forem atingidos no mesmo
        candle, o Stop Loss é executado primeiro.
        """
        high_p = float(candle["high"])
        low_p = float(candle["low"])
        close_p = float(candle["close"])
        label = str(candle.get("label", ""))
        trades_fechados: List[Dict[str, Any]] = []

        # 1. Verifica ordens pendentes
        restantes: List[Dict[str, Any]] = []
        for ordem in list(estado.get("ordens_pendentes", [])):
            if ordem.get("status", "pendente") != "pendente":
                continue
            lado = ordem["lado"]
            tipo = ordem["tipo"]
            gatilho = float(ordem["preco_gatilho"])
            acionou = False
            if lado == "BUY" and tipo == "LIMIT" and low_p <= gatilho:
                acionou = True
            elif lado == "SELL" and tipo == "LIMIT" and high_p >= gatilho:
                acionou = True
            elif lado == "BUY" and tipo == "STOP" and high_p >= gatilho:
                acionou = True
            elif lado == "SELL" and tipo == "STOP" and low_p <= gatilho:
                acionou = True

            if acionou:
                try:
                    cls.validar_margem(estado, lado, int(ordem["quantidade"]), gatilho)
                except ValueError:
                    # Sem margem no acionamento: ordem cancelada, não executa.
                    estado["ultimo_alerta"] = "Ordem pendente cancelada: margem insuficiente no acionamento."
                    continue
                trades_fechados.extend(
                    cls._aplicar_execucao(
                        estado=estado,
                        lado=lado,
                        quantidade=int(ordem["quantidade"]),
                        preco_exec=gatilho,
                        timestamp_label=label,
                        motivo_saida=f"{tipo.lower()}",
                        stop_loss=ordem.get("stop_loss"),
                        take_profit=ordem.get("take_profit"),
                        ticker=ticker,
                    )
                )
            else:
                restantes.append(ordem)
        estado["ordens_pendentes"] = restantes

        # 2. Verifica SL / TP da posição aberta (conservador: SL antes de TP)
        pos = estado["posicao"]
        qtd = int(pos.get("quantidade", 0))
        sl = pos.get("stop_loss")
        tp = pos.get("take_profit")
        if qtd > 0:
            if sl is not None and low_p <= float(sl):
                trades_fechados.extend(
                    cls._aplicar_execucao(
                        estado, "SELL", qtd, float(sl), label, motivo_saida="stop_loss", ticker=ticker
                    )
                )
            elif tp is not None and high_p >= float(tp):
                trades_fechados.extend(
                    cls._aplicar_execucao(
                        estado, "SELL", qtd, float(tp), label, motivo_saida="take_profit", ticker=ticker
                    )
                )
        elif qtd < 0:
            if sl is not None and high_p >= float(sl):
                trades_fechados.extend(
                    cls._aplicar_execucao(
                        estado, "BUY", abs(qtd), float(sl), label, motivo_saida="stop_loss", ticker=ticker
                    )
                )
            elif tp is not None and low_p <= float(tp):
                trades_fechados.extend(
                    cls._aplicar_execucao(
                        estado, "BUY", abs(qtd), float(tp), label, motivo_saida="take_profit", ticker=ticker
                    )
                )

        # 3. Liquidação por margem de manutenção (antes da marcação final):
        # se o candle cruzou o preço de liquidação, zera nele e cancela pendentes.
        pos = estado["posicao"]
        qtd = int(pos.get("quantidade", 0))
        preco_liq = cls._preco_liquidacao(estado)
        if qtd != 0 and preco_liq is not None:
            cruzou = (qtd > 0 and low_p <= preco_liq) or (qtd < 0 and high_p >= preco_liq)
            if cruzou:
                lado_fecho = "SELL" if qtd > 0 else "BUY"
                trades_fechados.extend(
                    cls._aplicar_execucao(
                        estado, lado_fecho, abs(qtd), round(preco_liq, 4), label,
                        motivo_saida="liquidacao_margem", ticker=ticker,
                    )
                )
                estado["ordens_pendentes"] = []
                estado["ultimo_alerta"] = (
                    "Posição liquidada: patrimônio atingiu a margem de manutenção de 20% da exposição."
                )

        # 4. Atualiza marcação a mercado
        cls._atualizar_metricas_patrimonio(estado, close_p)
        return trades_fechados

    @staticmethod
    def calcular_estatisticas(
        saldo_inicial: float,
        saldo_atual: float,
        pnl_aberto: float,
        drawdown_max_pct: float,
        trades: Sequence[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Calcula estatísticas consolidadas da sessão de treino."""
        total = len(trades)
        vencedores = sum(1 for t in trades if float(t.get("pnl_liquido", 0.0)) > 0)
        perdedores = sum(1 for t in trades if float(t.get("pnl_liquido", 0.0)) < 0)
        soma_ganhos = sum(
            float(t["pnl_liquido"]) for t in trades if float(t.get("pnl_liquido", 0.0)) > 0
        )
        soma_perdas = abs(
            sum(float(t["pnl_liquido"]) for t in trades if float(t.get("pnl_liquido", 0.0)) < 0)
        )
        pnl_realizado = round(sum(float(t.get("pnl_liquido", 0.0)) for t in trades), 2)
        taxas_totais = round(sum(float(t.get("taxas", 0.0)) for t in trades), 2)

        win_rate = round((vencedores / total) * 100.0, 1) if total > 0 else 0.0
        media_ganho = (soma_ganhos / vencedores) if vencedores > 0 else 0.0
        media_perda = (soma_perdas / perdedores) if perdedores > 0 else 0.0
        payoff = round(media_ganho / media_perda, 2) if media_perda > 0 else None
        profit_factor = round(soma_ganhos / soma_perdas, 2) if soma_perdas > 0 else None

        patrimonio = round(float(saldo_atual) + float(pnl_aberto), 2)
        retorno_pct = (
            round(((patrimonio - float(saldo_inicial)) / float(saldo_inicial)) * 100.0, 2)
            if saldo_inicial > 0
            else 0.0
        )

        return {
            "total_trades": total,
            "vencedores": vencedores,
            "perdedores": perdedores,
            "win_rate_pct": win_rate,
            "payoff": payoff,
            "profit_factor": profit_factor,
            "pnl_realizado": pnl_realizado,
            "taxas_totais": taxas_totais,
            "patrimonio_liquido": patrimonio,
            "retorno_pct": retorno_pct,
            "drawdown_max_pct": round(float(drawdown_max_pct), 2),
        }
