# Nucleo nativo (TV Box)

Inferencia da TinyMLP e do score logistico fora do Python, mesmo contrato
numerico de `barsi.domain.tiny_mlp` (tolerancia 1e-12 nos testes).

- `c/` — implementacao de referencia, sem alocacao, so libm.
  `make -C native test` compila `build/libbarsi_core.so` e roda o teste.
- `rust/` — mesma API em Rust (rlib + cdylib com FFI compativel com o C),
  para o servico continuo da TV Box. `cargo test --release` dentro de `rust/`.
- Python usa via ctypes quando a lib compilada existe (`BARSI_NATIVE=0` desliga);
  sem ela, cai para o forward em Python puro (comportamento atual).

## Motor de alocacao em Rust (paridade com o Python)

`rust/src/alocacao.rs` e o porte fiel de `barsi.domain.allocation`
(piso de DY, margem, veto DSS, tetos por ativo/setor, cotas inteiras,
sobra em caixa, motivos), sem dependencias externas. O Python continua
decidindo em producao; o Rust e o caminho verificavel para o app.

Paridade sem tolerancia (212 casos: carteira real, limites e gerados):

- `python native/rust/tests/gerar_vetores_paridade.py` regenera os
  vetores a partir do Python.
- `cargo test --release` dentro de `rust/` compara o Rust com os vetores.
- O pytest (`test_paridade_rust_vetores.py`) garante no CI que os
  vetores nao ficaram velhos em relacao ao Python. O CI atual nao tem
  Rust; o teste da crate roda local e no workflow android-rust quando
  ele for colado no GitHub.
