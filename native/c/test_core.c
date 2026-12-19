#include "barsi_core.h"
#include <math.h>
#include <stdio.h>
int main(void) {
    double x[8] = {0.9,0.8,0.7,0.6,0.5,0.4,0.3,0.2};
    double W1[48] = {0}; W1[0] = 2.0; /* neuronio 0 ouve x0 */
    double b1[6] = {0}, W2[6] = {1.5,0,0,0,0,0}, hidden[6];
    double p = barsi_mlp_forward(x,8,W1,b1,W2,-1.0,6,hidden);
    printf("p=%.6f hidden0=%.6f\n", p, hidden[0]);
    if (fabs(hidden[0] - tanh(1.8)) > 1e-12) return 1;
    double w[2] = {1.0,-1.0}, v[2] = {2.0,1.0};
    if (fabs(barsi_logistic(v,w,0.0,2) - barsi_sigmoid(1.0)) > 1e-12) return 2;
    puts("OK");
    return 0;
}
