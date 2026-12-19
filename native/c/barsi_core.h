/* Nucleo de inferencia para a TV Box (ARM64): sem alocacao, sem dependencias
 * alem de libm. Treino continua fora; aqui so forward/score. */
#ifndef BARSI_CORE_H
#define BARSI_CORE_H

double barsi_sigmoid(double x);

/* TinyMLP: x[n_inputs] -> tanh oculta[n_hidden] -> sigmoid.
 * W1 row-major [n_inputs][n_hidden]. hidden_out pode ser NULL. */
double barsi_mlp_forward(const double *x, int n_inputs,
                         const double *W1, const double *b1,
                         const double *W2, double b2, int n_hidden,
                         double *hidden_out);

/* Batch: X row-major [n_rows][n_inputs] -> out[n_rows]. Uma chamada FFI
 * para o radar inteiro; por chamada individual o overhead do ctypes
 * supera o ganho num modelo tao pequeno. */
void barsi_mlp_forward_batch(const double *X, int n_rows, int n_inputs,
                             const double *W1, const double *b1,
                             const double *W2, double b2, int n_hidden,
                             double *out);

/* Score logistico: sigmoid(dot(w, x) + b). */
double barsi_logistic(const double *x, const double *w, double b, int n);

#endif
