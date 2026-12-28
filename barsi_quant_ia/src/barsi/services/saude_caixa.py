"""Saude da caixa para a tela: servico, schema, memoria, disco e idade
dos dados, sem expor caminho, host nem segredo.

A ultima varredura de alertas (scan das 9h) nao tinha carimbo proprio:
so gravava alerta novo. O registro de sucesso vai para o audit_log
existente (acao ``scan_alertas``, sem ip/hostname), sem migracao de
schema; ate a primeira varredura apos esta entrega o campo declara
``None`` em vez de inventar uma hora.
"""
import os
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import psutil

ACAO_SCAN = "scan_alertas"


def registrar_scan_alertas(db_path: str, alertas_ativos: int = 0,
                           novos: int = 0) -> None:
    """Carimba o sucesso da varredura de alertas no audit_log."""
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO audit_log (action, target, reason)"
            " VALUES (?, ?, ?)",
            (ACAO_SCAN, "monitoramento",
             f"alertas_ativos={int(alertas_ativos)} novos={int(novos)}"),
        )
        conn.commit()


def _parse_ts(valor: Optional[str]) -> Optional[datetime]:
    """Aceita ISO com fuso (runs) e 'YYYY-MM-DD HH:MM:SS' UTC (audit)."""
    if not valor:
        return None
    texto = str(valor).strip()
    try:
        dt = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _idade_horas(dt: Optional[datetime], agora: datetime) -> Optional[float]:
    if dt is None:
        return None
    return round(max(0.0, (agora - dt).total_seconds()) / 3600.0, 1)


def _mb(bytes_: float) -> float:
    return round(bytes_ / (1024 * 1024), 1)


def _ler_banco(db_path: str) -> Dict[str, Any]:
    """Le schema e carimbos do SQLite; tabela ausente vira None."""
    info: Dict[str, Any] = {
        "schema_version": None,
        "ultima_varredura": None,
        "ultima_analise": None,
        "ultimo_pregao": None,
        "posicoes_atualizadas_em": None,
    }
    if not db_path or not os.path.exists(db_path):
        return info
    consultas = {
        "ultima_varredura": (
            "SELECT MAX(created_at) FROM audit_log WHERE action = ?",
            (ACAO_SCAN,),
        ),
        "ultima_analise": ("SELECT MAX(timestamp) FROM runs", ()),
        "ultimo_pregao": ("SELECT MAX(data_pregao) FROM price_history", ()),
        "posicoes_atualizadas_em": (
            "SELECT MAX(updated_at) FROM positions", ()),
    }
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            row = conn.execute("PRAGMA user_version").fetchone()
            info["schema_version"] = int(row[0]) if row else None
            for chave, (sql, params) in consultas.items():
                try:
                    linha = conn.execute(sql, params).fetchone()
                    info[chave] = linha[0] if linha else None
                except sqlite3.Error:
                    info[chave] = None
    except sqlite3.Error:
        return info
    return info


def coletar_saude_caixa(db_path: str, start_time: float,
                        agora: Optional[datetime] = None) -> Dict[str, Any]:
    """Monta o painel de saude; nunca inclui caminho, host ou segredo."""
    agora = agora or datetime.now(timezone.utc)
    banco = _ler_banco(db_path)

    mem = psutil.virtual_memory()
    rss_mb = _mb(psutil.Process().memory_info().rss)
    memoria = {
        "total_mb": _mb(mem.total),
        "disponivel_mb": _mb(mem.available),
        "uso_pct": round(float(mem.percent), 1),
        "processo_rss_mb": rss_mb,
    }

    # Disco do volume onde o banco mora, sem revelar o caminho.
    alvo_disco = os.path.dirname(os.path.abspath(db_path)) if db_path else "."
    try:
        uso = shutil.disk_usage(alvo_disco)
        disco = {
            "total_mb": _mb(uso.total),
            "livre_mb": _mb(uso.free),
            "uso_pct": round(uso.used / uso.total * 100, 1) if uso.total else None,
        }
    except OSError:
        disco = {"total_mb": None, "livre_mb": None, "uso_pct": None}

    banco_mb = None
    if db_path and os.path.exists(db_path):
        banco_mb = _mb(os.path.getsize(db_path))

    scan_dt = _parse_ts(banco["ultima_varredura"])
    analise_dt = _parse_ts(banco["ultima_analise"])
    posicoes_dt = _parse_ts(banco["posicoes_atualizadas_em"])

    idade_dados_dias = None
    if banco["ultimo_pregao"]:
        try:
            pregao = datetime.fromisoformat(
                str(banco["ultimo_pregao"])[:10]).date()
            idade_dados_dias = (agora.date() - pregao).days
        except ValueError:
            idade_dados_dias = None

    alertas = []
    if disco["livre_mb"] is not None and (
            disco["livre_mb"] < 500 or (disco["uso_pct"] or 0) >= 90):
        alertas.append("Disco com pouco espaco livre")
    if memoria["uso_pct"] >= 90:
        alertas.append("Memoria sob pressao")
    if idade_dados_dias is not None and idade_dados_dias > 4:
        alertas.append("Precos sem pregao novo ha mais de 4 dias")
    if scan_dt is None:
        alertas.append("Varredura de alertas ainda sem registro")

    return {
        "estado": "atencao" if alertas else "ok",
        "alertas": alertas,
        "servico": {
            "status": "online",
            "uptime_sec": int(max(0.0, time.time() - start_time)),
        },
        "schema_version": banco["schema_version"],
        "memoria": memoria,
        "disco": disco,
        "banco_mb": banco_mb,
        "ultima_varredura": {
            "em": scan_dt.isoformat() if scan_dt else None,
            "idade_horas": _idade_horas(scan_dt, agora),
        },
        "ultima_analise": {
            "em": analise_dt.isoformat() if analise_dt else None,
            "idade_horas": _idade_horas(analise_dt, agora),
        },
        "dados": {
            "ultimo_pregao": banco["ultimo_pregao"],
            "idade_dias": idade_dados_dias,
            "posicoes_atualizadas_em": (
                posicoes_dt.isoformat() if posicoes_dt else None),
        },
    }
