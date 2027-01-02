"""Ponte ctypes para o nucleo nativo (native/rust ou native/c).

Carrega se a lib compilada existir; BARSI_NATIVE=0 desliga. Sem a lib, retorna None
e quem chama usa o caminho Python puro — comportamento atual preservado.
Caminho da lib: BARSI_NATIVE_LIB, native/build/libbarsi_core.so ou
native/rust/target/release/(libbarsi_core.so|barsi_core.dll).
"""
import ctypes
import os
from typing import Any, Dict, List, Optional

_lib = None
_lib_path = None
_tried = False
_w1_cache: Dict[int, Any] = {}

# Simbolos que so a lib Rust exporta. A lib C de referencia tem so a
# TinyMLP/logistico; carregar ela quando a Rust tambem existe fazia
# Monte Carlo e fronteira cairem em Python puro em silencio (medido:
# fronteira 2,1 s contra 1,6 ms no host, docs/estudo-estrangulamento-quant.md).
_SIMBOLOS_QUANT = ("barsi_monte_carlo", "barsi_fronteira_eficiente")


def _flat_w1_array(W1, n_inputs: int, n_hidden: int):
    key = id(W1)
    cached = _w1_cache.get(key)
    if cached is not None and cached[0] is W1:
        return cached[1]
    flat_w1 = [W1[i][j] for i in range(n_inputs) for j in range(n_hidden)]
    c_arr = (ctypes.c_double * len(flat_w1))(*flat_w1)
    if len(_w1_cache) > 16:
        _w1_cache.clear()
    _w1_cache[key] = (W1, c_arr)
    return c_arr


def _tem_quant(lib) -> bool:
    return all(hasattr(lib, simbolo) for simbolo in _SIMBOLOS_QUANT)


def _selecionar_lib(candidatos, explicito: bool = False):
    """Primeira lib carregavel com os simbolos quant; senao a primeira.

    Caminho explicito (BARSI_NATIVE_LIB) e escolha do operador: vale
    so ele, mesmo sem os simbolos quant.
    """
    primeira = None
    for path in candidatos:
        if not os.path.exists(path):
            continue
        try:
            lib = ctypes.CDLL(path)
        except OSError:
            continue
        if explicito or _tem_quant(lib):
            return lib, path
        if primeira is None:
            primeira = (lib, path)
    return primeira if primeira is not None else (None, None)


def motor_ativo() -> Dict[str, Any]:
    """Qual motor esta valendo, para conferir na caixa sem adivinhar."""
    lib = _load()
    return {
        "nativo": lib is not None,
        "quant_nativo": bool(lib is not None and _tem_quant(lib)),
        "lib": os.path.basename(_lib_path) if _lib_path else None,
    }


def _load():
    global _lib, _lib_path, _tried
    if _tried:
        return _lib
    _tried = True
    _lib_path = None
    if os.environ.get("BARSI_NATIVE") == "0":
        return None
    explicito = bool(os.environ.get("BARSI_NATIVE_LIB"))
    if explicito:
        candidatos = [os.environ["BARSI_NATIVE_LIB"]]
    else:
        candidatos = []
        aqui = os.path.dirname(os.path.abspath(__file__))
        lib_names = ("barsi_core.dll", "libbarsi_core.so") if os.name == "nt" else ("libbarsi_core.so",)
        for subir in (3, 4, 2):  # repo local e layout da TV Box (src/barsi)
            raiz = os.path.abspath(os.path.join(aqui, *([".."] * subir)))
            candidatos.append(os.path.join(raiz, "native", "build", "libbarsi_core.so"))
            for lname in lib_names:
                candidatos.append(os.path.join(raiz, "native", "rust", "target", "release", lname))
    lib, _lib_path = _selecionar_lib(candidatos, explicito=explicito)
    if lib is None:
        return None
    dptr = ctypes.POINTER(ctypes.c_double)
    lib.barsi_mlp_forward.restype = ctypes.c_double
    lib.barsi_mlp_forward.argtypes = [
        dptr, ctypes.c_int, dptr, dptr, dptr,
        ctypes.c_double, ctypes.c_int, dptr,
    ]
    lib.barsi_mlp_forward_batch.restype = None
    lib.barsi_mlp_forward_batch.argtypes = [
        dptr, ctypes.c_int, ctypes.c_int, dptr, dptr, dptr,
        ctypes.c_double, ctypes.c_int, dptr,
    ]

    if hasattr(lib, "barsi_monte_carlo"):
        lib.barsi_monte_carlo.restype = ctypes.c_int
        lib.barsi_monte_carlo.argtypes = [
            ctypes.c_double, ctypes.c_double, ctypes.c_int,
            ctypes.c_double, ctypes.c_double, ctypes.c_int,
            ctypes.c_uint64, dptr,
        ]
    if hasattr(lib, "barsi_fronteira_eficiente"):
        lib.barsi_fronteira_eficiente.restype = ctypes.c_int
        lib.barsi_fronteira_eficiente.argtypes = [
            dptr, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_uint64, dptr, dptr, dptr, dptr,
        ]
    if hasattr(lib, "barsi_market_maker_sim"):
        lib.barsi_market_maker_sim.restype = ctypes.c_int
        lib.barsi_market_maker_sim.argtypes = [
            ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
            ctypes.c_int, ctypes.c_double, ctypes.c_int, ctypes.c_uint64,
            ctypes.c_double, ctypes.c_double, ctypes.c_double, dptr,
        ]
    if hasattr(lib, "barsi_iforest_score"):
        i32p = ctypes.POINTER(ctypes.c_int32)
        f32p = ctypes.POINTER(ctypes.c_float)
        lib.barsi_iforest_score.restype = ctypes.c_double
        lib.barsi_iforest_score.argtypes = [
            f32p, ctypes.c_int, i32p, i32p, i32p, f32p, i32p,
            ctypes.c_int, ctypes.c_int, ctypes.c_double,
        ]

    if hasattr(lib, "barsi_pares_correlacao"):
        i32p = ctypes.POINTER(ctypes.c_int32)
        lib.barsi_pares_correlacao.restype = ctypes.c_int
        lib.barsi_pares_correlacao.argtypes = [
            dptr, ctypes.c_int, ctypes.c_int, ctypes.c_int, dptr, i32p,
        ]
        lib.barsi_metricas.restype = ctypes.c_int
        lib.barsi_metricas.argtypes = [
            dptr, ctypes.c_int, ctypes.c_int, ctypes.c_double, dptr,
        ]
        lib.barsi_clusterizar.restype = ctypes.c_int
        lib.barsi_clusterizar.argtypes = [
            dptr, i32p, ctypes.c_int, ctypes.c_int, ctypes.c_int, i32p, i32p,
        ]

    _lib = lib
    return lib


def mlp_forward_native(x: List[float], W1, b1, W2, b2: float) -> Optional[float]:
    lib = _load()
    if lib is None:
        return None
    n_inputs, n_hidden = len(x), len(b1)
    arr = lambda vals: (ctypes.c_double * len(vals))(*vals)  # noqa: E731
    return lib.barsi_mlp_forward(
        arr(x), n_inputs, _flat_w1_array(W1, n_inputs, n_hidden), arr(b1),
        arr(W2), b2, n_hidden, None,
    )


def mlp_forward_batch_native(rows, W1, b1, W2, b2: float):
    """Radar inteiro numa chamada so; None se nativo indisponivel."""
    lib = _load()
    if lib is None or not rows:
        return None
    n_inputs, n_hidden = len(rows[0]), len(b1)
    flat_x = [v for row in rows for v in row]
    arr = lambda vals: (ctypes.c_double * len(vals))(*vals)  # noqa: E731
    out = (ctypes.c_double * len(rows))()
    lib.barsi_mlp_forward_batch(
        arr(flat_x), len(rows), n_inputs, _flat_w1_array(W1, n_inputs, n_hidden),
        arr(b1), arr(W2), b2, n_hidden, out,
    )
    return list(out)


def iforest_score_native(
    features, children_left, children_right, feature_idx,
    threshold, n_node_samples, c_max_samples: float,
) -> Optional[float]:
    """Travessia zero-copy de todas as arvores do Isolation Forest em Rust."""
    lib = _load()
    if lib is None or not hasattr(lib, "barsi_iforest_score"):
        return None
    n_trees, max_nodes = children_left.shape
    score = lib.barsi_iforest_score(
        features.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        int(features.shape[0]),
        children_left.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
        children_right.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
        feature_idx.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
        threshold.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
        n_node_samples.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
        int(n_trees),
        int(max_nodes),
        float(c_max_samples),
    )
    return None if score != score else float(score)  # NaN check


def monte_carlo_native(
    patrimonio: float, aporte_mensal: float, meses: int,
    retorno_ano: float, vol_ano: float, simulacoes: int, seed: int,
) -> Optional[Dict[str, Any]]:
    lib = _load()
    if lib is None or not hasattr(lib, "barsi_monte_carlo"):
        return None
    out = (ctypes.c_double * 3)()
    rc = lib.barsi_monte_carlo(
        float(patrimonio), float(aporte_mensal), int(meses),
        float(retorno_ano), float(vol_ano), int(simulacoes), int(seed), out,
    )
    if rc != 0:
        return None
    return {
        "p10": out[0], "p50": out[1], "p90": out[2],
        "meses": meses, "aporte_mensal": aporte_mensal,
    }


def fronteira_eficiente_native(
    tickers: List[str], rets_por_ticker: Dict[str, List[float]],
    periodos_ano: int, simulacoes: int, seed: int,
) -> Optional[Dict[str, Any]]:
    lib = _load()
    if lib is None or not hasattr(lib, "barsi_fronteira_eficiente") or len(tickers) < 2:
        return None
    n_ativos = len(tickers)
    n_amostras = len(rets_por_ticker[tickers[0]])
    if n_amostras < 2:
        return None
    flat = [v for t in tickers for v in rets_por_ticker[t]]
    rets_arr = (ctypes.c_double * len(flat))(*flat)
    w_sharpe = (ctypes.c_double * n_ativos)()
    s_sharpe = (ctypes.c_double * 3)()
    w_minvol = (ctypes.c_double * n_ativos)()
    s_minvol = (ctypes.c_double * 3)()

    rc = lib.barsi_fronteira_eficiente(
        rets_arr, n_ativos, n_amostras, int(periodos_ano), int(simulacoes),
        int(seed), w_sharpe, s_sharpe, w_minvol, s_minvol,
    )
    if rc != 0:
        return None

    def _fmt(weights, stats):
        return {
            "pesos": {t: round(weights[i], 3) for i, t in enumerate(tickers) if weights[i] >= 0.01},
            "retorno_anualizado": stats[0],
            "volatilidade_anualizada": stats[1],
            "sharpe": stats[2],
        }

    return {
        "maior_sharpe": _fmt(w_sharpe, s_sharpe),
        "menor_volatilidade": _fmt(w_minvol, s_minvol),
        "ativos": tickers,
        "amostras": n_amostras,
    }


def market_maker_sim_native(
    vol_implicita: float, vol_realizada: float, spot: float, strike: float,
    dias: int, spread: float, simulacoes: int, seed: int,
    custo_hedge_bps: float, prob_gap_diaria: float, gap_vol: float,
) -> Optional[Dict[str, float]]:
    lib = _load()
    if lib is None or not hasattr(lib, "barsi_market_maker_sim"):
        return None
    out = (ctypes.c_double * 7)()
    rc = lib.barsi_market_maker_sim(
        float(vol_implicita), float(vol_realizada), float(spot), float(strike),
        int(dias), float(spread), int(simulacoes), int(seed),
        float(custo_hedge_bps), float(prob_gap_diaria), float(gap_vol), out,
    )
    if rc != 0:
        return None
    return {
        "vol_implicita": vol_implicita, "vol_realizada": vol_realizada,
        "preco_justo": out[0], "premio_vendido": out[1],
        "lucro_medio": out[2], "desvio": out[3],
        "pct_lucrativas": out[4], "custo_hedge_medio": out[5],
        "lucro_p10": out[6],
        "custo_hedge_bps": custo_hedge_bps,
        "prob_gap_diaria": prob_gap_diaria, "gap_vol": gap_vol,
    }


def pares_correlacao_native(tickers, series, minimo):
    """Pares (a, b, correlacao, amostras) via Rust; None sem a lib nova.

    Monta a matriz uniao das datas com NaN nos buracos; o alinhamento
    por data e a conta de Pearson rodam no nucleo, mesma ordem de soma
    e arredondamento do Python.
    """
    lib = _load()
    if lib is None or not hasattr(lib, "barsi_pares_correlacao") or len(tickers) < 2:
        return None
    datas = sorted(set().union(*(series[t] for t in tickers)))
    if not datas:
        return None
    nan = float("nan")
    flat = [series[t].get(d, nan) for t in tickers for d in datas]
    n_pares = len(tickers) * (len(tickers) - 1) // 2
    corr = (ctypes.c_double * n_pares)()
    amostras = (ctypes.c_int32 * n_pares)()
    rc = lib.barsi_pares_correlacao(
        (ctypes.c_double * len(flat))(*flat), len(tickers), len(datas),
        int(minimo), corr, amostras,
    )
    if rc != 0:
        return None
    pares = []
    par = 0
    for i, a in enumerate(tickers):
        for b in tickers[i + 1:]:
            if amostras[par] >= 0:
                pares.append({"a": a, "b": b, "correlacao": corr[par],
                              "amostras": amostras[par]})
            par += 1
    return pares


def metricas_native(precos, periodos_ano, taxa_livre_ano):
    """Metricas de risco via Rust; None sem a lib nova."""
    lib = _load()
    if lib is None or not hasattr(lib, "barsi_metricas"):
        return None
    out = (ctypes.c_double * 6)()
    rc = lib.barsi_metricas(
        (ctypes.c_double * len(precos))(*precos), len(precos),
        int(periodos_ano), float(taxa_livre_ano), out,
    )
    if rc != 0:
        return None
    if out[0] < 2:
        return {"amostras": int(out[0])}
    return {
        "amostras": int(out[0]),
        "retorno_anualizado": out[1],
        "volatilidade_anualizada": out[2],
        "sharpe": out[3],
        "drawdown_maximo": out[4],
        "var95_periodo": out[5],
    }


def clusterizar_native(tickers, series, k, max_iter, centroides_idx):
    """Atribuicao de cluster por ticker via Rust; None sem a lib nova
    ou com historico curto (o Python declara o ramo vazio)."""
    lib = _load()
    if lib is None or not hasattr(lib, "barsi_clusterizar") or len(tickers) < 2:
        return None
    flat = [p for t in tickers for p in series[t]]
    tamanhos = [len(series[t]) for t in tickers]
    out = (ctypes.c_int32 * len(tickers))()
    rc = lib.barsi_clusterizar(
        (ctypes.c_double * len(flat))(*flat),
        (ctypes.c_int32 * len(tamanhos))(*tamanhos), len(tickers),
        int(k), int(max_iter),
        (ctypes.c_int32 * len(centroides_idx))(*centroides_idx), out,
    )
    if rc != 0:
        return None
    return list(out)
