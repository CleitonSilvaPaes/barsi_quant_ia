"""Execucao agendada do monitoramento: varre e notifica alertas novos."""
import asyncio
from datetime import date

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.adapters.notifications.telegram_adapter import TelegramNotifier
from barsi.config import settings
from barsi.domain.calendario_b3 import eh_dia_pregao
from barsi.services.monitoramento_service import MonitoramentoService


async def main() -> None:
    if not eh_dia_pregao(date.today()):
        print("sem pregao hoje: scan de alertas pulado")
        return
    repo = BudgetRepository(settings.sqlite_db_path)
    resultado = MonitoramentoService(repo).varrer()
    novos = resultado["novos"]
    print(resultado)
    if novos and settings.telegram_bot_token and settings.telegram_chat_id:
        linhas = [f"- {a['mensagem']}" for a in novos]
        notifier = TelegramNotifier(
            settings.telegram_bot_token, settings.telegram_chat_id)
        await notifier.notify(
            "Alertas da carteira Barsi", "\n".join(linhas), level="alert")


if __name__ == "__main__":
    asyncio.run(main())
