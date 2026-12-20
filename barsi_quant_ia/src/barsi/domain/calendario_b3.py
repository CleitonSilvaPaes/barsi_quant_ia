"""Calendario de pregoes da B3: dias sem sessao de negociacao.

Fonte: calendario oficial de feriados da B3 2026 (Oficio Circular
003/2026-VNC, errata 041/2026-VNC) e 2027 (Oficio Circular 057/2026-VNC).
Inclui vesperas sem sessao (24 e 31/12), Carnaval e Corpus Christi.
Feriados municipais/estaduais de SP nao param a B3 desde 2022.
Atualizar a cada dezembro, quando a B3 publica o ano seguinte.
"""
from datetime import date

# Dias uteis sem sessao de negociacao (acoes, FIIs, ETFs, derivativos).
SEM_PREGAO = frozenset({
    # 2026
    date(2026, 1, 1),    # Confraternizacao Universal
    date(2026, 2, 16),   # Carnaval (segunda)
    date(2026, 2, 17),   # Carnaval (terca)
    date(2026, 4, 3),    # Sexta-feira Santa
    date(2026, 4, 21),   # Tiradentes
    date(2026, 5, 1),    # Dia do Trabalho
    date(2026, 6, 4),    # Corpus Christi
    date(2026, 9, 7),    # Independencia
    date(2026, 10, 12),  # Aparecida
    date(2026, 11, 2),   # Finados
    date(2026, 11, 20),  # Consciencia Negra
    date(2026, 12, 24),  # vespera de Natal (sem sessao)
    date(2026, 12, 25),  # Natal
    date(2026, 12, 31),  # ultimo dia do ano (sem sessao)
    # 2027
    date(2027, 1, 1),
    date(2027, 2, 8),
    date(2027, 2, 9),
    date(2027, 3, 26),
    date(2027, 4, 21),
    date(2027, 5, 27),
    date(2027, 9, 7),
    date(2027, 10, 12),
    date(2027, 11, 2),
    date(2027, 11, 15),
    date(2027, 12, 24),
    date(2027, 12, 31),
})


def eh_dia_pregao(dia: date) -> bool:
    """True se a B3 tem sessao de negociacao na data."""
    return dia.weekday() < 5 and dia not in SEM_PREGAO
