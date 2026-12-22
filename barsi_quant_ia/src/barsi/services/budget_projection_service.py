"""Serviço de Domínio para Projeção Orçamentária e Sincronização Dinâmica da Aba Budget_Manager_Fluxo."""
import json
import os
from typing import Any, Dict, List, Optional

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.infra.logging import logger
from barsi.services.ofx_service import ResumoExtratoMes

DEFAULT_LAYOUT_PATH = os.path.join(os.path.dirname(__file__), "budget_layout.json")


class BudgetProjectionService:
    """Encapsula a inteligência de conciliação e projeção orçamentária para planilhas e relatórios."""

    def __init__(
        self,
        budget_repo: BudgetRepository,
        sheets_adapter: Any = None,
        layout_path: Optional[str] = None,
        layout: Optional[Dict[str, Any]] = None,
    ):
        self.budget_repo = budget_repo
        self.sheets_adapter = sheets_adapter
        self.layout = layout if layout is not None else self.load_budget_layout(layout_path)

    @staticmethod
    def load_budget_layout(layout_path: Optional[str] = None) -> Dict[str, Any]:
        """Carrega o mapeamento declarativo de linhas e categorias da planilha orçamentária."""
        target = layout_path or DEFAULT_LAYOUT_PATH
        with open(target, "r", encoding="utf-8") as f:
            data = json.load(f)
        if "rows" not in data or "sheet_name" not in data:
            raise ValueError(f"Layout orçamentário inválido em '{target}': chaves obrigatórias ausentes.")
        return data

    @classmethod
    def required_expense_keys(cls, layout: Optional[Dict[str, Any]] = None) -> List[str]:
        """Retorna todas as chaves de despesas consultadas pelo layout orçamentário."""
        cfg = layout if layout is not None else cls.load_budget_layout()
        rows_cfg = cfg["rows"]
        keys: List[str] = list(cfg.get("saldo_anterior_keys", []))
        keys.extend(item["label"] for item in rows_cfg.get("fixed_expenses", []))
        if "saldo_ant_caixa" in rows_cfg:
            keys.append(rows_cfg["saldo_ant_caixa"]["label"])
        keys.extend(item["label"] for item in rows_cfg.get("variable_expenses", []))
        return keys

    @staticmethod
    def col_idx_to_letter(idx: int) -> str:
        """Converte índice numérico (1, 2, 3...) em letra de coluna Excel/Sheets (A, B, C...)."""
        if idx < 1:
            raise ValueError(f"Índice de coluna inválido: {idx} (deve ser >= 1)")
        string = ""
        while idx > 0:
            idx, remainder = divmod(idx - 1, 26)
            string = chr(65 + remainder) + string
        return string

    def sync_budget_manager(self, resumos: Dict[str, ResumoExtratoMes], spreadsheet: Any = None) -> bool:
        """Sincroniza os valores de conciliação de extratos com a aba configurada em budget_layout.json."""
        if not resumos:
            logger.warning("budget_manager_empty_resumos")
            return False

        sh = spreadsheet
        if sh is None and self.sheets_adapter is not None:
            if hasattr(self.sheets_adapter, "_get_client_and_spreadsheet"):
                sh = self.sheets_adapter._get_client_and_spreadsheet()

        if sh is None:
            logger.warning("budget_manager_spreadsheet_not_provided")
            return False

        sheet_name = self.layout.get("sheet_name", "Budget_Manager_Fluxo")
        worksheet_titles = [w.title for w in sh.worksheets()]
        if sheet_name not in worksheet_titles:
            logger.warning("budget_manager_sheet_not_found", sheet_name=sheet_name)
            return False

        ws = sh.worksheet(sheet_name)
        all_rows = ws.get_all_values()
        if len(all_rows) < 10:
            return False

        meses_pt = {
            "01": "Janeiro", "02": "Fevereiro", "03": "Março", "04": "Abril",
            "05": "Maio", "06": "Junho", "07": "Julho", "08": "Agosto",
            "09": "Setembro", "10": "Outubro", "11": "Novembro", "12": "Dezembro"
        }

        meses_ordenados = sorted([
            m for m, r in resumos.items()
            if r.total_entradas > 0 or r.total_saidas > 0 or r.salario_entradas > 0 or r.compras_acoes_barsi > 0
        ])
        if len(meses_ordenados) == 0:
            logger.warning("budget_manager_no_active_months")
            return False

        headers = ["Item / Descrição Orçamentária"]
        for m in meses_ordenados:
            ano, mes = m.split("-")
            headers.append(f"{meses_pt.get(mes, mes)}/{ano} (R$)")

        ultimo_mes_chave = meses_ordenados[-1]
        ano_ult, mes_ult = ultimo_mes_chave.split("-")
        mes_ult_nome = meses_pt.get(mes_ult, mes_ult)
        mes_ult_abrev = mes_ult_nome[:3].upper()
        ano_ult_abrev = ano_ult[2:]

        headers.extend([
            "Variação Nominal (R$)",
            f"% Orçamento {mes_ult_nome[:3]}",
            "Status de Execução",
            "Meio de Liquidação"
        ])

        total_cols = len(headers)
        if ws.col_count < total_cols:
            ws.add_cols(total_cols - ws.col_count)
        elif ws.col_count > total_cols:
            ws.delete_columns(total_cols + 1, ws.col_count)

        body_merges = {
            'requests': [
                {'unmergeCells': {'range': {'sheetId': ws.id, 'startRowIndex': 3, 'endRowIndex': 6, 'startColumnIndex': 0, 'endColumnIndex': 16}}},
                {'mergeCells': {'range': {'sheetId': ws.id, 'startRowIndex': 3, 'endRowIndex': 4, 'startColumnIndex': 0, 'endColumnIndex': 4}, 'mergeType': 'MERGE_ALL'}},
                {'mergeCells': {'range': {'sheetId': ws.id, 'startRowIndex': 4, 'endRowIndex': 5, 'startColumnIndex': 0, 'endColumnIndex': 4}, 'mergeType': 'MERGE_ALL'}},
                {'mergeCells': {'range': {'sheetId': ws.id, 'startRowIndex': 5, 'endRowIndex': 6, 'startColumnIndex': 0, 'endColumnIndex': 4}, 'mergeType': 'MERGE_ALL'}},
                {'mergeCells': {'range': {'sheetId': ws.id, 'startRowIndex': 3, 'endRowIndex': 4, 'startColumnIndex': 4, 'endColumnIndex': 8}, 'mergeType': 'MERGE_ALL'}},
                {'mergeCells': {'range': {'sheetId': ws.id, 'startRowIndex': 4, 'endRowIndex': 5, 'startColumnIndex': 4, 'endColumnIndex': 8}, 'mergeType': 'MERGE_ALL'}},
                {'mergeCells': {'range': {'sheetId': ws.id, 'startRowIndex': 5, 'endRowIndex': 6, 'startColumnIndex': 4, 'endColumnIndex': 8}, 'mergeType': 'MERGE_ALL'}},
                {'mergeCells': {'range': {'sheetId': ws.id, 'startRowIndex': 3, 'endRowIndex': 4, 'startColumnIndex': 8, 'endColumnIndex': 12}, 'mergeType': 'MERGE_ALL'}},
                {'mergeCells': {'range': {'sheetId': ws.id, 'startRowIndex': 4, 'endRowIndex': 5, 'startColumnIndex': 8, 'endColumnIndex': 12}, 'mergeType': 'MERGE_ALL'}},
                {'mergeCells': {'range': {'sheetId': ws.id, 'startRowIndex': 5, 'endRowIndex': 6, 'startColumnIndex': 8, 'endColumnIndex': 12}, 'mergeType': 'MERGE_ALL'}},
                {'mergeCells': {'range': {'sheetId': ws.id, 'startRowIndex': 3, 'endRowIndex': 4, 'startColumnIndex': 12, 'endColumnIndex': 16}, 'mergeType': 'MERGE_ALL'}},
                {'mergeCells': {'range': {'sheetId': ws.id, 'startRowIndex': 4, 'endRowIndex': 5, 'startColumnIndex': 12, 'endColumnIndex': 16}, 'mergeType': 'MERGE_ALL'}},
                {'mergeCells': {'range': {'sheetId': ws.id, 'startRowIndex': 5, 'endRowIndex': 6, 'startColumnIndex': 12, 'endColumnIndex': 16}, 'mergeType': 'MERGE_ALL'}},
            ]
        }
        try:
            sh.batch_update(body_merges)
        except Exception as e:
            logger.warning("batch_update_merges_warning", error=str(e))

        header_row = int(self.layout.get("header_row", 9))
        range_h = f"A{header_row}:{self.col_idx_to_letter(total_cols)}{header_row}"
        ws.update(range_name=range_h, values=[headers], value_input_option="USER_ENTERED")

        rows_cfg = self.layout["rows"]
        r_sal = rows_cfg["salario"]
        r_prov = rows_cfg["proventos"]
        r_saldo_ant = rows_cfg["saldo_anterior"]
        r_tot_ent = rows_cfg["total_entradas"]
        r_fatura = rows_cfg["fatura_cartao"]
        fixed_list = rows_cfg["fixed_expenses"]
        r_tot_fix = rows_cfg["total_fixas"]
        r_saldo_cx = rows_cfg["saldo_ant_caixa"]["row"]
        lbl_saldo_cx = rows_cfg["saldo_ant_caixa"]["label"]
        r_dep_res = rows_cfg["novo_deposito_reserva"]
        r_tot_res = rows_cfg["total_reserva"]
        r_acoes = rows_cfg["aportes_acoes"]
        r_fiis = rows_cfg["aportes_fiis"]
        r_tot_ap = rows_cfg["total_aportes"]
        var_list = rows_cfg["variable_expenses"]
        r_tot_var = rows_cfg["total_variaveis"]
        r_tot_sai = rows_cfg["total_saidas"]
        r_residual = rows_cfg["saldo_livre_residual"]
        saldo_keys = self.layout.get("saldo_anterior_keys", ["Saldo Inicial Nov/26", "Saldo Inicial"])

        updates = []

        for col_idx, m in enumerate(meses_ordenados, start=2):
            c_let = self.col_idx_to_letter(col_idx)
            r = resumos[m]

            expenses = self.budget_repo.get_all_expenses(m)

            def _expense(name: str) -> float:
                val = expenses.get(name, 0.0)
                if val == 0.0:
                    logger.debug("expense_missing_in_db", mes=m, category=name)
                return val

            salario = round(r.salario_entradas, 2)
            proventos = round(r.proventos_recebidos, 2)
            saldo_ant = 0.0
            for sk in saldo_keys:
                saldo_ant = _expense(sk)
                if saldo_ant:
                    break

            updates.append({"range": f"{c_let}{r_sal}", "values": [[salario]]})
            updates.append({"range": f"{c_let}{r_prov}", "values": [[proventos]]})
            updates.append({"range": f"{c_let}{r_saldo_ant}", "values": [[saldo_ant]]})
            updates.append({"range": f"{c_let}{r_tot_ent}", "values": [[f"=SUM({c_let}{r_sal}:{c_let}{r_saldo_ant})"]]})

            fatura = round(r.faturas_cartao, 2)
            updates.append({"range": f"{c_let}{r_fatura}", "values": [[fatura]]})
            for fx in fixed_list:
                updates.append({"range": f"{c_let}{fx['row']}", "values": [[_expense(fx["label"])]]})
            last_fixed_row = fixed_list[-1]["row"] if fixed_list else r_fatura
            updates.append({"range": f"{c_let}{r_tot_fix}", "values": [[f"=SUM({c_let}{r_fatura}:{c_let}{last_fixed_row})"]]})

            saldo_ant_caixa = _expense(lbl_saldo_cx)
            novo_dep = round(r.reserva_rdb, 2)
            updates.append({"range": f"{c_let}{r_saldo_cx}", "values": [[saldo_ant_caixa]]})
            updates.append({"range": f"{c_let}{r_dep_res}", "values": [[novo_dep]]})
            updates.append({"range": f"{c_let}{r_tot_res}", "values": [[f"={c_let}{r_saldo_cx}+{c_let}{r_dep_res}"]]})

            acoes = round(r.compras_acoes_barsi, 2)
            fiis = round(r.compras_fiis, 2)
            if acoes > 0:
                updates.append({"range": f"{c_let}{r_acoes}", "values": [[acoes]]})
            else:
                updates.append({"range": f"{c_let}{r_acoes}", "values": [['=SUMIFS(Screener_BEST_Custodia!O10:O19; Screener_BEST_Custodia!B10:B19; "<>*FII*"; Screener_BEST_Custodia!P10:P19; "ACUMULAR")']]})

            if fiis > 0:
                updates.append({"range": f"{c_let}{r_fiis}", "values": [[fiis]]})
            else:
                updates.append({"range": f"{c_let}{r_fiis}", "values": [['=SUMIFS(Screener_BEST_Custodia!O10:O19; Screener_BEST_Custodia!B10:B19; "*FII*"; Screener_BEST_Custodia!P10:P19; "ACUMULAR")']]})
            updates.append({"range": f"{c_let}{r_tot_ap}", "values": [[f"=SUM({c_let}{r_acoes}:{c_let}{r_fiis})"]]})

            for vx in var_list:
                updates.append({"range": f"{c_let}{vx['row']}", "values": [[_expense(vx["label"])]]})
            first_var_row = var_list[0]["row"]
            last_var_row = var_list[-1]["row"]
            updates.append({"range": f"{c_let}{r_tot_var}", "values": [[f"=SUM({c_let}{first_var_row}:{c_let}{last_var_row})"]]})
            updates.append({"range": f"{c_let}{r_tot_sai}", "values": [[f"={c_let}{r_tot_fix}+{c_let}{r_dep_res}+{c_let}{r_tot_ap}+{c_let}{r_tot_var}"]]})
            updates.append({"range": f"{c_let}{r_residual}", "values": [[f"={c_let}{r_tot_ent}-{c_let}{r_tot_sai}"]]})

        ultimo_col = self.col_idx_to_letter(1 + len(meses_ordenados))
        penultimo_col = self.col_idx_to_letter(1 + len(meses_ordenados) - 1) if len(meses_ordenados) >= 2 else ultimo_col
        var_col = self.col_idx_to_letter(1 + len(meses_ordenados) + 1)
        pct_col = self.col_idx_to_letter(1 + len(meses_ordenados) + 2)

        row_start = int(self.layout.get("data_row_start", 11))
        row_end = int(self.layout.get("data_row_end", 45))
        skip_rows = set(self.layout.get("skip_formula_rows", [15, 16, 24, 25, 29, 30, 34, 35, 42, 43]))

        for r_num in range(row_start, row_end + 1):
            if r_num in skip_rows:
                continue
            updates.append({"range": f"{var_col}{r_num}", "values": [[f"={ultimo_col}{r_num}-{penultimo_col}{r_num}"]]})
            updates.append({"range": f"{pct_col}{r_num}", "values": [[f"={ultimo_col}{r_num}/{ultimo_col}${r_tot_ent}"]]})

        updates.append({"range": "A4", "values": [[f"ENTRADAS TOTAIS ({mes_ult_abrev}/{ano_ult_abrev})"]]})
        updates.append({"range": "A5", "values": [[f"={ultimo_col}{r_tot_ent}"]]})
        updates.append({"range": "A6", "values": [["Salário + Proventos + Saldo anterior"]]})

        updates.append({"range": "E4", "values": [["SAÍDAS FIXAS OBRIGATÓRIAS"]]})
        updates.append({"range": "E5", "values": [[f"={ultimo_col}{r_tot_fix}"]]})
        updates.append({"range": "E6", "values": [[f"=TEXT({ultimo_col}{r_tot_fix}/{ultimo_col}{r_tot_ent}; \"0,0%\") & \" da renda comprometida\""]]})

        updates.append({"range": "I4", "values": [["APORTES + RESERVA"]]})
        updates.append({"range": "I5", "values": [[f"={ultimo_col}{r_dep_res}+{ultimo_col}{r_tot_ap}"]]})
        updates.append({"range": "I6", "values": [[f"=TEXT(({ultimo_col}{r_dep_res}+{ultimo_col}{r_tot_ap})/{ultimo_col}{r_tot_ent}; \"0,0%\") & \" de taxa de poupança\""]]})

        updates.append({"range": "M4", "values": [["SALDO LIVRE RESIDUAL"]]})
        updates.append({"range": "M5", "values": [[f"={ultimo_col}{r_residual}"]]})
        updates.append({"range": "M6", "values": [["Folga livre pós-contas e aportes"]]})

        title_cell = self.layout.get("title_cell", "A8")
        mes_ini_nome = meses_pt.get(meses_ordenados[0].split("-")[1], "").upper()
        mes_fim_nome = mes_ult_nome.upper()
        updates.append({"range": title_cell, "values": [[f"CONCILIAÇÃO ORÇAMENTÁRIA DETALHADA ({mes_ini_nome} A {mes_fim_nome} {ano_ult})"]]})

        ws.batch_update(updates, value_input_option="USER_ENTERED")
        logger.info("budget_manager_dynamic_synced", months=len(meses_ordenados), updates=len(updates))
        return True
