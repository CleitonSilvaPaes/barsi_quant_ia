"""Ponte ctypes para o nucleo nativo (native/c ou native/rust).

Carrega se a lib compilada existir; BARSI_NATIVE=0 desliga. Sem a lib, retorna None
e quem chama usa o caminho Python puro — comportamento atual preservado.
Caminho da lib: BARSI_NATIVE_LIB ou native/build/libbarsi_core.so na raiz
do repositorio.
"""
import ctypes
import os
from typing import List, Optional

_lib = None
_tried = False


def _load():
    global _lib, _tried
    if _tried:
        return _lib
    _tried = True
    if os.environ.get("BARSI_NATIVE") == "0":
        return None
    candidatos = []
    if os.environ.get("BARSI_NATIVE_LIB"):
        candidatos.append(os.environ["BARSI_NATIVE_LIB"])
    aqui = os.path.dirname(os.path.abspath(__file__))
    for subir in (3, 4, 2):  # repo local e layout da TV Box (src/barsi)
        raiz = os.path.abspath(os.path.join(aqui, *([".."] * subir)))
        candidatos.append(os.path.join(raiz, "native", "build", "libbarsi_core.so"))
    lib = None
    for path in candidatos:
        try:
            lib = ctypes.CDLL(path)
            break
        except OSError:
            continue
    if lib is None:
        return None
    dptr = ctypes.POINTER(ctypes.c_double)
    lib.barsi_mlp_forward.restype = ctypes.c_double
    lib.barsi_mlp_forward.argtypes = [dptr, ctypes.c_int, dptr, dptr, dptr,
                                      ctypes.c_double, ctypes.c_int, dptr]
    lib.barsi_mlp_forward_batch.restype = None
    lib.barsi_mlp_forward_batch.argtypes = [dptr, ctypes.c_int, ctypes.c_int,
                                            dptr, dptr, dptr, ctypes.c_double,
                                            ctypes.c_int, dptr]
    _lib = lib
    return lib


def mlp_forward_native(x: List[float], W1, b1, W2, b2: float) -> Optional[float]:
    lib = _load()
    if lib is None:
        return None
    n_inputs, n_hidden = len(x), len(b1)
    flat_w1 = [W1[i][j] for i in range(n_inputs) for j in range(n_hidden)]
    arr = lambda vals: (ctypes.c_double * len(vals))(*vals)  # noqa: E731
    return lib.barsi_mlp_forward(arr(x), n_inputs, arr(flat_w1), arr(b1),
                                 arr(W2), b2, n_hidden, None)


def mlp_forward_batch_native(rows, W1, b1, W2, b2: float):
    """Radar inteiro numa chamada so; None se nativo indisponivel."""
    lib = _load()
    if lib is None or not rows:
        return None
    n_inputs, n_hidden = len(rows[0]), len(b1)
    flat_x = [v for row in rows for v in row]
    flat_w1 = [W1[i][j] for i in range(n_inputs) for j in range(n_hidden)]
    arr = lambda vals: (ctypes.c_double * len(vals))(*vals)  # noqa: E731
    out = (ctypes.c_double * len(rows))()
    lib.barsi_mlp_forward_batch(arr(flat_x), len(rows), n_inputs, arr(flat_w1),
                                arr(b1), arr(W2), b2, n_hidden, out)
    return list(out)
