from datetime import date, timedelta

from barsi.domain.calendario_b3 import SEM_PREGAO, eh_dia_pregao


def test_semana_natal_2026():
    assert eh_dia_pregao(date(2026, 12, 21))       # segunda, pregao
    assert eh_dia_pregao(date(2026, 12, 23))       # quarta, ultimo antes do Natal
    assert not eh_dia_pregao(date(2026, 12, 24))   # quinta, vespera sem sessao
    assert not eh_dia_pregao(date(2026, 12, 25))   # sexta, Natal
    assert eh_dia_pregao(date(2026, 12, 28))       # segunda, volta
    assert eh_dia_pregao(date(2026, 12, 30))       # ultimo pregao de 2026
    assert not eh_dia_pregao(date(2026, 12, 31))
    assert not eh_dia_pregao(date(2027, 1, 1))
    assert eh_dia_pregao(date(2027, 1, 4))         # primeiro pregao de 2027


def test_fim_de_semana_e_feriados():
    assert not eh_dia_pregao(date(2026, 12, 20))   # domingo
    assert not eh_dia_pregao(date(2026, 12, 19))   # sabado
    assert not eh_dia_pregao(date(2027, 2, 8))     # Carnaval
    assert eh_dia_pregao(date(2027, 2, 10))        # Cinzas: tem pregao (13h)
    assert eh_dia_pregao(date(2026, 7, 9))         # feriado SP: B3 abre


def test_contagem_pregoes():
    for ano, esperado in ((2026, 247), (2027, 249)):
        dias = [date(ano, 1, 1) + timedelta(days=i) for i in range(365)]
        assert sum(eh_dia_pregao(d) for d in dias) == esperado, ano
    assert all(d.weekday() < 5 for d in SEM_PREGAO)
