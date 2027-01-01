"""Conferencia de leitura do fechamento mensal (cadencia do roadmap).

Somente leitura sobre o banco canonico: declara o que ja fechou e o
que esta pendente no mes, sem inventar numero. A rotina mensal:

- Ultimo pregao do mes (caixa ligada): a varredura das 9h coleta
  proventos e data-com; o snapshot mensal grava a posicao do mes.
- Primeiro pregao do mes seguinte: a varredura coleta o rendimento
  deliberado no fim do mes anterior (FIIs) e carimba sucesso.
- O investidor gera e importa o OFX do mes fechado: e ele que traz
  os movimentos RDB posteriores a ancora do caixa.
- Depois do salario (dia 5 ou 8): sugestao de aporte do mes novo,
  com o valor configurado vigente; o dia 1 so vira o valor, o
  dinheiro existe a partir do recebimento.

Cada item volta com estado ``ok``/``pendente``/``informativo`` e o
detalhe lido do banco; ausencia vira pendencia declarada, nunca
zero disfarcado de medido.
"""
import calendar
import os
import sqlite3
from datetime import date, timedelta
from typing import Any, Dict, List, Optional


def _mes_anterior(hoje: date) -> str:
    primeiro = hoje.replace(day=1)
    return (primeiro - timedelta(days=1)).strftime("%Y-%m")


def _validar_mes(mes: Optional[str], hoje: date) -> str:
    if not mes:
        return _mes_anterior(hoje)
    texto = str(mes).strip()
    partes = texto.split("-")
    if len(partes) != 2 or len(partes[0]) != 4 or len(partes[1]) != 2:
        raise ValueError("mes deve ser YYYY-MM")
    ano, numero = int(partes[0]), int(partes[1])
    if not 1 <= numero <= 12:
        raise ValueError("mes deve ser YYYY-MM")
    return f"{ano:04d}-{numero:02d}"


def _fim_do_mes(mes: str) -> date:
    ano, numero = int(mes[:4]), int(mes[5:7])
    return date(ano, numero, calendar.monthrange(ano, numero)[1])


def _consulta(conn: sqlite3.Connection, sql: str,
              params: tuple = ()) -> Optional[tuple]:
    try:
        return conn.execute(sql, params).fetchone()
    except sqlite3.Error:
        return None


def conferir_fechamento_mensal(
    db_path: str,
    user_id: int = 1,
    mes: Optional[str] = None,
    hoje: Optional[date] = None,
) -> Dict[str, Any]:
    """Le o estado do fechamento do mes; nao escreve nada no banco."""
    hoje = hoje or date.today()
    mes = _validar_mes(mes, hoje)
    fim = _fim_do_mes(mes)
    itens: List[Dict[str, Any]] = []

    def item(chave: str, titulo: str, estado: str, detalhe: str,
             dados: Optional[Dict[str, Any]] = None) -> None:
        itens.append({
            "chave": chave, "titulo": titulo, "estado": estado,
            "detalhe": detalhe, "dados": dados or {},
        })

    if not db_path or not os.path.exists(db_path):
        item("banco", "Banco", "pendente",
             "banco nao encontrado; nada foi conferido")
        return {"mes": mes, "itens": itens,
                "pendencias": ["banco nao encontrado"],
                "fechado": False}

    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
        # 1. Snapshot mensal gravado no mes.
        linha = _consulta(
            conn,
            "SELECT data_snapshot, patrimonio_total, cotas_totais"
            " FROM portfolio_snapshots"
            " WHERE user_id = ? AND substr(data_snapshot, 1, 7) = ?"
            " ORDER BY data_snapshot DESC LIMIT 1",
            (user_id, mes))
        if linha:
            item("snapshot", "Snapshot do mes", "ok",
                 f"gravado em {linha[0]}",
                 {"data": linha[0], "patrimonio_bolsa": linha[1],
                  "cotas": linha[2]})
        else:
            item("snapshot", "Snapshot do mes", "pendente",
                 f"nenhum snapshot de {mes} gravado")

        # 2. Ancora do caixa e idade dela no fim do mes.
        linha = _consulta(
            conn,
            "SELECT data, valor FROM saldo_caixa_registros"
            " WHERE user_id = ? AND data <= ?"
            " ORDER BY data DESC, id DESC LIMIT 1",
            (user_id, fim.isoformat()))
        if linha:
            ancora = date.fromisoformat(linha[0])
            idade = (fim - ancora).days
            estado = "ok" if ancora.strftime("%Y-%m") == mes else "pendente"
            detalhe = (f"ancora de {linha[0]} ({idade} dias no fim"
                       f" do mes)")
            if estado == "pendente":
                detalhe += "; OFX do mes ou registro novo atualiza"
            item("caixa", "Caixa (ancora)", estado, detalhe,
                 {"data_base": linha[0], "valor": linha[1],
                  "idade_dias_fim_mes": idade})
        else:
            item("caixa", "Caixa (ancora)", "pendente",
                 "nenhuma ancora de caixa registrada")

        # 3. OFX do mes: transacoes do mes sao a evidencia da importacao.
        linha = _consulta(
            conn,
            "SELECT COUNT(*) FROM transacoes"
            " WHERE user_id = ? AND mes_ano = ?",
            (user_id, mes))
        total_ofx = int(linha[0]) if linha else 0
        if total_ofx:
            item("ofx", "OFX do mes", "ok",
                 f"{total_ofx} transacoes de {mes} importadas",
                 {"transacoes": total_ofx})
        else:
            item("ofx", "OFX do mes", "pendente",
                 f"nenhuma transacao de {mes}; gerar e importar o OFX")

        # 4. Varredura das 9h com sucesso depois do fim do mes
        #    (coleta o rendimento deliberado no fechamento).
        linha = _consulta(
            conn,
            "SELECT MAX(created_at) FROM audit_log"
            " WHERE action = 'scan_alertas'")
        ultima = linha[0] if linha else None
        if ultima and str(ultima)[:10] > fim.isoformat():
            item("varredura", "Varredura pos-fechamento", "ok",
                 f"ultimo sucesso em {str(ultima)[:16]}",
                 {"ultima_varredura": ultima})
        elif ultima:
            item("varredura", "Varredura pos-fechamento", "pendente",
                 f"ultimo sucesso em {str(ultima)[:16]}, antes do"
                 " fim do mes; caixa ligada no primeiro pregao coleta",
                 {"ultima_varredura": ultima})
        else:
            item("varredura", "Varredura pos-fechamento", "pendente",
                 "nenhum sucesso de varredura registrado")

        # 5. Proventos recebidos no mes (informativo: zero pode ser
        #    verdade, nao pendencia automatica).
        linha = _consulta(
            conn,
            "SELECT COUNT(*), COALESCE(SUM(valor_total), 0)"
            " FROM dividends_received WHERE mes_ano = ?"
            " AND (user_id = ? OR (user_id IS NULL AND ? = 1))",
            (mes, user_id, user_id))
        qtd = int(linha[0]) if linha else 0
        soma = round(float(linha[1]), 2) if linha else 0.0
        item("proventos", "Proventos do mes", "informativo",
             f"{qtd} registros somando R$ {soma:.2f} em {mes}",
             {"registros": qtd, "total": soma})

        # 6. Aporte configurado vigente e proximo programado.
        linha = _consulta(
            conn,
            "SELECT valor, vigencia_inicio FROM aporte_mensal_config"
            " WHERE user_id = ? AND vigencia_inicio <= ?"
            " ORDER BY vigencia_inicio DESC, id DESC LIMIT 1",
            (user_id, hoje.isoformat()))
        proximo = _consulta(
            conn,
            "SELECT valor, vigencia_inicio FROM aporte_mensal_config"
            " WHERE user_id = ? AND vigencia_inicio > ?"
            " ORDER BY vigencia_inicio ASC, id ASC LIMIT 1",
            (user_id, hoje.isoformat()))
        if linha:
            detalhe = (f"R$ {float(linha[0]):.2f} vigente desde"
                       f" {linha[1]}; sugestao depois do salario"
                       " (dia 5 ou 8)")
            dados = {"valor": linha[0], "vigencia_inicio": linha[1]}
            if proximo:
                detalhe += (f"; programado R$ {float(proximo[0]):.2f}"
                            f" a partir de {proximo[1]}")
                dados["programado"] = {"valor": proximo[0],
                                       "vigencia_inicio": proximo[1]}
            item("aporte", "Aporte configurado", "ok", detalhe, dados)
        else:
            item("aporte", "Aporte configurado", "pendente",
                 "nenhum aporte configurado vigente")

    pendencias = [f"{i['titulo']}: {i['detalhe']}"
                  for i in itens if i["estado"] == "pendente"]
    return {"mes": mes, "itens": itens, "pendencias": pendencias,
            "fechado": not pendencias}
