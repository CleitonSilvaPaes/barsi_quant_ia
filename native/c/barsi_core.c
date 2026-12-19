#include "barsi_core.h"
#include <math.h>
#include <stddef.h>

double barsi_sigmoid(double x) {
    if (x >= 0.0) return 1.0 / (1.0 + exp(-x));
    double e = exp(x);
    return e / (1.0 + e);
}

double barsi_mlp_forward(const double *x, int n_inputs,
                         const double *W1, const double *b1,
                         const double *W2, double b2, int n_hidden,
                         double *hidden_out) {
    double z_out = b2;
    for (int j = 0; j < n_hidden; j++) {
        double z = b1[j];
        for (int i = 0; i < n_inputs; i++) z += W1[i * n_hidden + j] * x[i];
        double h = tanh(z);
        if (hidden_out != NULL) hidden_out[j] = h;
        z_out += W2[j] * h;
    }
    return barsi_sigmoid(z_out);
}

double barsi_logistic(const double *x, const double *w, double b, int n) {
    double z = b;
    for (int i = 0; i < n; i++) z += w[i] * x[i];
    return barsi_sigmoid(z);
}

void barsi_mlp_forward_batch(const double *X, int n_rows, int n_inputs,
                             const double *W1, const double *b1,
                             const double *W2, double b2, int n_hidden,
                             double *out) {
    for (int r = 0; r < n_rows; r++)
        out[r] = barsi_mlp_forward(X + r * n_inputs, n_inputs, W1, b1, W2,
                                   b2, n_hidden, NULL);
}
