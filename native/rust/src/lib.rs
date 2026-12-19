//! Nucleo de inferencia da TV Box em Rust: mesmo contrato do C
//! (forward TinyMLP + score logistico), sem alocacao no caminho quente.

pub fn sigmoid(x: f64) -> f64 {
    if x >= 0.0 { 1.0 / (1.0 + (-x).exp()) } else { let e = x.exp(); e / (1.0 + e) }
}

/// W1 row-major [n_inputs][n_hidden].
pub fn mlp_forward(x: &[f64], w1: &[f64], b1: &[f64], w2: &[f64], b2: f64) -> f64 {
    let n_hidden = b1.len();
    let mut z_out = b2;
    for j in 0..n_hidden {
        let mut z = b1[j];
        for (i, xi) in x.iter().enumerate() { z += w1[i * n_hidden + j] * xi; }
        z_out += w2[j] * z.tanh();
    }
    sigmoid(z_out)
}

pub fn mlp_forward_batch(xs: &[f64], n_inputs: usize, w1: &[f64], b1: &[f64], w2: &[f64], b2: f64) -> Vec<f64> {
    xs.chunks_exact(n_inputs).map(|x| mlp_forward(x, w1, b1, w2, b2)).collect()
}

pub fn logistic(x: &[f64], w: &[f64], b: f64) -> f64 {
    sigmoid(x.iter().zip(w).map(|(a, c)| a * c).sum::<f64>() + b)
}

/// FFI compativel com native/c/barsi_core.h.
#[no_mangle]
pub extern "C" fn barsi_mlp_forward(
    x: *const f64, n_inputs: i32, w1: *const f64, b1: *const f64,
    w2: *const f64, b2: f64, n_hidden: i32, _hidden_out: *mut f64,
) -> f64 {
    let (ni, nh) = (n_inputs as usize, n_hidden as usize);
    unsafe {
        mlp_forward(
            std::slice::from_raw_parts(x, ni),
            std::slice::from_raw_parts(w1, ni * nh),
            std::slice::from_raw_parts(b1, nh),
            std::slice::from_raw_parts(w2, nh),
            b2,
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn mlp_zero_eh_meio() {
        assert_eq!(mlp_forward(&[0.5; 8], &[0.0; 48], &[0.0; 6], &[0.0; 6], 0.0), 0.5);
    }
    #[test]
    fn logistic_confere() {
        assert!((logistic(&[2.0, 1.0], &[1.0, -1.0], 0.0) - sigmoid(1.0)).abs() < 1e-12);
    }
}

#[no_mangle]
pub extern "C" fn barsi_mlp_forward_batch(
    x: *const f64, n_rows: i32, n_inputs: i32, w1: *const f64, b1: *const f64,
    w2: *const f64, b2: f64, n_hidden: i32, out: *mut f64,
) {
    let (nr, ni, nh) = (n_rows as usize, n_inputs as usize, n_hidden as usize);
    unsafe {
        let xs = std::slice::from_raw_parts(x, nr * ni);
        let (w1s, b1s, w2s) = (
            std::slice::from_raw_parts(w1, ni * nh),
            std::slice::from_raw_parts(b1, nh),
            std::slice::from_raw_parts(w2, nh),
        );
        let outs = std::slice::from_raw_parts_mut(out, nr);
        for (r, chunk) in xs.chunks_exact(ni).enumerate() {
            outs[r] = mlp_forward(chunk, w1s, b1s, w2s, b2);
        }
    }
}
