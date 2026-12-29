"""Execucao agendada do monitoramento: varre e notifica alertas novos."""
import asyncio
from datetime import date

from barsi.adapters.history.budget_repository import BudgetRepository
from barsi.adapters.notifications.telegram_adapter import TelegramNotifier
from barsi.config import settings
from barsi.domain.calendario_b3 import eh_dia_pregao
from barsi.services.anuncios_oficiais import coletar_anuncios
from barsi.services.monitoramento_service import MonitoramentoService
from barsi.services.proventos_b3 import coletar as coletar_proventos_b3


async def main() -> None:
    if not eh_dia_pregao(date.today()):
        print("sem pregao hoje: scan de alertas pulado")
        return
    repo = BudgetRepository(settings.sqlite_db_path)
    try:
        coleta = coletar_proventos_b3(
            repo, [p.ticker for p in repo.load_positions()])
        print(f"proventos anunciados B3: {coleta}")
    except Exception as exc:  # coleta nunca derruba o scan de alertas
        print(f"coleta de proventos anunciados falhou: {exc}")
    try:
        anuncios = coletar_anuncios(
            repo, [p.ticker for p in repo.load_positions()])
        print(f"anuncios oficiais data-com futuro: {anuncios}")
    except Exception as exc:
        print(f"coleta de anuncios oficiais falhou: {exc}")
    try:
        from barsi.services.sentimento_noticias import coletar_carteira
        sentimento = coletar_carteira(
            settings.sqlite_db_path,
            [p.ticker for p in repo.load_positions()])
        print(f"sentimento Trade Score: {sentimento}")
    except Exception as exc:  # coleta nunca derruba o scan de alertas
        print(f"coleta de sentimento falhou: {exc}")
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
