# Nucleo nativo (TV Box)

Inferencia da TinyMLP e do score logistico fora do Python, mesmo contrato
numerico de `barsi.domain.tiny_mlp` (tolerancia 1e-12 nos testes).

- `c/` — implementacao de referencia, sem alocacao, so libm.
  `make -C native test` compila `build/libbarsi_core.so` e roda o teste.
- `rust/` — mesma API em Rust (rlib + cdylib com FFI compativel com o C),
  para o servico continuo da TV Box. `cargo test --release` dentro de `rust/`.
- Python usa via ctypes somente com `BARSI_NATIVE=1` e a lib compilada;
  sem ela, cai para o forward em Python puro (comportamento atual).
