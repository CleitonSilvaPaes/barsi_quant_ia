"""FII Screener Conservador (P/VP, Vacancia Fisica e Dividend Yield Barsi).

Avalia Fundos Imobiliarios de Tijolo e Papel sob criterios conservadores:
- FII Tijolo/Shoppings: DY >= 8% a.a., P/VP <= 1.05, Vacancia <= 10%
- FII Papel/CRI: DY >= 10% a.a., P/VP <= 1.05
- Emite alerta de 'FII_CARO' quando P/VP > 1.10 ou Vacancia > 10%.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from barsi.domain.rules import calcular_margem_seguranca, calcular_preco_teto
from barsi.infra.logging import logger

FIIS_RADAR_DEFAULT: List[Dict[str, Any]] = [
    {"ticker": "HGLG11", "tipo": "FII Tijolo", "pvp": 1.02, "vacancia": 5.5},
    {"ticker": "BTLG11", "tipo": "FII Tijolo", "pvp": 0.99, "vacancia": 2.0},
    {"ticker": "XPLG11", "tipo": "FII Tijolo", "pvp": 0.95, "vacancia": 4.2},
    {"ticker": "KNRI11", "tipo": "FII Tijolo", "pvp": 0.98, "vacancia": 3.8},
    {"ticker": "XPML11", "tipo": "FII Shoppings", "pvp": 1.01, "vacancia": 3.1},
    {"ticker": "VISC11", "tipo": "FII Shoppings", "pvp": 0.96, "vacancia": 5.0},
    {"ticker": "MXRF11", "tipo": "FII Papel", "pvp": 1.03, "vacancia": 0.0},
    {"ticker": "KNCR11", "tipo": "FII Papel", "pvp": 1.02, "vacancia": 0.0},
    {"ticker": "HGCR11", "tipo": "FII Papel", "pvp": 0.99, "vacancia": 0.0},
    {"ticker": "CPTS11", "tipo": "FII Papel", "pvp": 0.93, "vacancia": 0.0},
]


class FiiScreenerService:
    """Screening quantitativo conservador de FIIs no metodo Barsi."""

    @staticmethod
    def evaluate_fii(
        ticker: str,
        preco_atual: float,
        div_proj_anual: float,
        pvp: float = 1.0,
        vacancia_pct: float = 0.0,
        tipo: str = "FII Tijolo",
    ) -> Dict[str, Any]:
        """Classifica um FII com base em Yield Barsi, P/VP e Vacancia Fisica."""
        dy_pct = round((div_proj_anual / preco_atual) * 100.0, 2) if preco_atual > 0 else 0.0
        teto = calcular_preco_teto(div_proj_anual, preco_atual, ticker=ticker, setor=tipo)
        margem = calcular_margem_seguranca(teto, preco_atual)

        is_papel = "papel" in tipo.lower() or "cri" in tipo.lower()
        dy_min = 10.0 if is_papel else 8.0

        alertas: List[str] = []
        if pvp > 1.10:
            alertas.append(f"P/VP esticado ({pvp:.2f} > 1.10)")
        if not is_papel and vacancia_pct > 10.0:
            alertas.append(f"Vacancia elevada ({vacancia_pct:.1f}% > 10%)")
        if dy_pct < dy_min:
            alertas.append(f"DY abaixo do corte ({dy_pct:.1f}% < {dy_min:.0f}%)")

        if pvp > 1.10 or (not is_papel and vacancia_pct > 10.0):
            status = "FII_CARO"
        elif dy_pct >= dy_min and pvp <= 1.05 and (is_papel or vacancia_pct <= 10.0):
            status = "COMPRA_BARSI"
        else:
            status = "OBSERVAR"

        return {
            "ticker": ticker.upper(),
            "tipo": tipo,
            "preco_atual": round(preco_atual, 2),
            "preco_teto": round(teto, 2),
            "margem_seguranca": round(margem, 1),
            "dy_pct": dy_pct,
            "pvp": round(pvp, 2),
            "vacancia_pct": round(vacancia_pct, 1),
            "status": status,
            "alertas": alertas,
        }

    @classmethod
    async def screen_fiis(
        cls,
        market_adapter: Any,
        canonical_positions: Optional[List[Any]] = None,
        fii_list: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        """Executa varredura de FIIs consultando cotacoes via MarketDataPort."""
        targets = fii_list or FIIS_RADAR_DEFAULT
        pos_map = {p.ticker.upper(): p for p in (canonical_positions or [])}
        resultados: List[Dict[str, Any]] = []

        for item in targets:
            ticker = item["ticker"].upper()
            tipo = item.get("tipo", "FII Tijolo")
            pvp = float(item.get("pvp", 1.0))
            vacancia = float(item.get("vacancia", 0.0))
            try:
                hist = await market_adapter.get_history(ticker, period="1mo")
                if not hist:
                    continue
                preco = float(hist[-1].close)
                if preco <= 0.01:
                    continue
                pos = pos_map.get(ticker)
                if pos and getattr(pos, "div_proj", 0.0) > 0:
                    div_anual = float(pos.div_proj)
                else:
                    div_anual = preco * (0.105 if "papel" in tipo.lower() else 0.088)

                avaliacao = cls.evaluate_fii(
                    ticker=ticker,
                    preco_atual=preco,
                    div_proj_anual=div_anual,
                    pvp=pvp,
                    vacancia_pct=vacancia,
                    tipo=tipo,
                )
                avaliacao["na_carteira"] = ticker in pos_map
                resultados.append(avaliacao)
            except Exception as exc:
                logger.debug("fii_screener_ticker_failed", ticker=ticker, error=str(exc))

        # Prioriza COMPRA_BARSI e maior margem
        ordem = {"COMPRA_BARSI": 0, "OBSERVAR": 1, "FII_CARO": 2}
        resultados.sort(key=lambda x: (ordem.get(x["status"], 9), -x["margem_seguranca"]))
        return resultados

    @classmethod
    def format_telegram_summary(cls, items: List[Dict[str, Any]], max_items: int = 8) -> str:
        if not items:
            return "🏢 *FII Screener Barsi*: Nenhum FII avaliado no momento."
        linhas = []
        for f in items[:max_items]:
            badge = "🟢" if f["status"] == "COMPRA_BARSI" else ("🔴" if f["status"] == "FII_CARO" else "🟡")
            linhas.append(
                f"{badge} *{f['ticker']}* ({f['tipo']}): R$ {f['preco_atual']:.2f} | "
                f"DY {f['dy_pct']:.1f}% | P/VP {f['pvp']:.2f} | Vac {f['vacancia_pct']:.1f}%"
            )
        return (
            f"🏢 *FII Screener Barsi ({len(items)} avaliados)*\n"
            f"━━━━━━━━━━━━━━━━━━━━━\n\n" + "\n".join(linhas)
        )
