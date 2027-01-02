//! Nucleo de inferencia e simulacao quantitativa da TV Box em Rust.
//! Expoe ABI C segura (validacao de ponteiros nulos e dimensoes) para
//! TinyMLP, score logistico, Monte Carlo, Fronteira Eficiente e Market Maker.

pub mod alocacao;
pub mod jni_android;

use std::f64::consts::FRAC_1_SQRT_2;

pub fn sigmoid(x: f64) -> f64 {
    if x >= 0.0 {
        1.0 / (1.0 + (-x).exp())
    } else {
        let e = x.exp();
        e / (1.0 + e)
    }
}

/// W1 row-major [n_inputs][n_hidden].
pub fn mlp_forward(x: &[f64], w1: &[f64], b1: &[f64], w2: &[f64], b2: f64) -> f64 {
    let n_hidden = b1.len();
    let mut z_out = b2;
    for j in 0..n_hidden {
        let mut z = b1[j];
        for (i, xi) in x.iter().enumerate() {
            z += w1[i * n_hidden + j] * xi;
        }
        z_out += w2[j] * z.tanh();
    }
    sigmoid(z_out)
}

pub fn mlp_forward_batch(
    xs: &[f64],
    n_inputs: usize,
    w1: &[f64],
    b1: &[f64],
    w2: &[f64],
    b2: f64,
) -> Vec<f64> {
    xs.chunks_exact(n_inputs)
        .map(|x| mlp_forward(x, w1, b1, w2, b2))
        .collect()
}

pub fn logistic(x: &[f64], w: &[f64], b: f64) -> f64 {
    sigmoid(x.iter().zip(w).map(|(a, c)| a * c).sum::<f64>() + b)
}

/// PRNG deterministico SplitMix64 + Box-Muller (sem dependencias externas).
struct Rng {
    state: u64,
    spare: Option<f64>,
}

impl Rng {
    fn new(seed: u64) -> Self {
        Self {
            state: seed.wrapping_add(0x9E37_79B9_7F4A_7C15),
            spare: None,
        }
    }

    #[inline]
    fn next_u64(&mut self) -> u64 {
        self.state = self.state.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.state;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }

    #[inline]
    fn next_f64(&mut self) -> f64 {
        // Uniforme em (0, 1) evitando exatamente 0.0 para ln()
        ((self.next_u64() >> 11) as f64 + 0.5) * (1.0 / 9_007_199_254_740_992.0)
    }

    #[inline]
    fn gauss(&mut self, mu: f64, sigma: f64) -> f64 {
        if let Some(s) = self.spare.take() {
            return mu + sigma * s;
        }
        let u1 = self.next_f64();
        let u2 = self.next_f64();
        let mag = (-2.0 * u1.ln()).sqrt();
        let angle = 2.0 * std::f64::consts::PI * u2;
        self.spare = Some(mag * angle.sin());
        mu + sigma * (mag * angle.cos())
    }
}

/// Aproximacao de erf(x) com erro < 1.5e-7 (Abramowitz & Stegun 7.1.26) — zero libc extra.
#[inline]
fn erf_approx(x: f64) -> f64 {
    let sign = if x < 0.0 { -1.0 } else { 1.0 };
    let ax = x.abs();
    let t = 1.0 / (1.0 + 0.3275911 * ax);
    let poly = t
        * (0.254829592
            + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429))));
    sign * (1.0 - poly * (-ax * ax).exp())
}

#[inline]
fn norm_cdf(x: f64) -> f64 {
    0.5 * (1.0 + erf_approx(x * FRAC_1_SQRT_2))
}

#[inline]
fn bs_call(spot: f64, strike: f64, tempo: f64, vol: f64, taxa: f64) -> f64 {
    if tempo <= 0.0 {
        return (spot - strike).max(0.0);
    }
    let sqrt_t = tempo.sqrt();
    let d1 = ((spot / strike).ln() + (taxa + vol * vol * 0.5) * tempo) / (vol * sqrt_t);
    let d2 = d1 - vol * sqrt_t;
    spot * norm_cdf(d1) - strike * (-taxa * tempo).exp() * norm_cdf(d2)
}

#[inline]
fn bs_delta(spot: f64, strike: f64, tempo: f64, vol: f64, taxa: f64) -> f64 {
    if tempo <= 0.0 {
        return if spot > strike { 1.0 } else { 0.0 };
    }
    let d1 = ((spot / strike).ln() + (taxa + vol * vol * 0.5) * tempo) / (vol * tempo.sqrt());
    norm_cdf(d1)
}

// ----------------- FFI SEGURA -----------------

#[no_mangle]
pub extern "C" fn barsi_mlp_forward(
    x: *const f64,
    n_inputs: i32,
    w1: *const f64,
    b1: *const f64,
    w2: *const f64,
    b2: f64,
    n_hidden: i32,
    _hidden_out: *mut f64,
) -> f64 {
    if x.is_null()
        || w1.is_null()
        || b1.is_null()
        || w2.is_null()
        || n_inputs <= 0
        || n_hidden <= 0
    {
        return f64::NAN;
    }
    let (ni, nh) = (n_inputs as usize, n_hidden as usize);
    let Some(w1_len) = ni.checked_mul(nh) else {
        return f64::NAN;
    };
    unsafe {
        mlp_forward(
            std::slice::from_raw_parts(x, ni),
            std::slice::from_raw_parts(w1, w1_len),
            std::slice::from_raw_parts(b1, nh),
            std::slice::from_raw_parts(w2, nh),
            b2,
        )
    }
}

#[no_mangle]
pub extern "C" fn barsi_mlp_forward_batch(
    x: *const f64,
    n_rows: i32,
    n_inputs: i32,
    w1: *const f64,
    b1: *const f64,
    w2: *const f64,
    b2: f64,
    n_hidden: i32,
    out: *mut f64,
) {
    if x.is_null()
        || w1.is_null()
        || b1.is_null()
        || w2.is_null()
        || out.is_null()
        || n_rows <= 0
        || n_inputs <= 0
        || n_hidden <= 0
    {
        return;
    }
    let (nr, ni, nh) = (n_rows as usize, n_inputs as usize, n_hidden as usize);
    let (Some(x_len), Some(w1_len)) = (nr.checked_mul(ni), ni.checked_mul(nh)) else {
        return;
    };
    unsafe {
        let xs = std::slice::from_raw_parts(x, x_len);
        let (w1s, b1s, w2s) = (
            std::slice::from_raw_parts(w1, w1_len),
            std::slice::from_raw_parts(b1, nh),
            std::slice::from_raw_parts(w2, nh),
        );
        let outs = std::slice::from_raw_parts_mut(out, nr);
        for (r, chunk) in xs.chunks_exact(ni).enumerate() {
            outs[r] = mlp_forward(chunk, w1s, b1s, w2s, b2);
        }
    }
}

/// Monte Carlo de projecao patrimonial. out_percentis: [p10, p50, p90].
#[no_mangle]
pub extern "C" fn barsi_monte_carlo(
    patrimonio: f64,
    aporte_mensal: f64,
    meses: i32,
    retorno_ano: f64,
    vol_ano: f64,
    simulacoes: i32,
    seed: u64,
    out_percentis: *mut f64,
) -> i32 {
    if out_percentis.is_null() || meses < 0 || simulacoes <= 0 || retorno_ano <= -1.0 || vol_ano < 0.0
    {
        return -1;
    }
    let n_sim = simulacoes as usize;
    let n_meses = meses as usize;
    let mut rng = Rng::new(seed);
    let mu_m = retorno_ano.ln_1p() / 12.0;
    let sigma_m = vol_ano / 12.0_f64.sqrt();
    let drift = mu_m - 0.5 * sigma_m * sigma_m;

    let mut finais = Vec::with_capacity(n_sim);
    for _ in 0..n_sim {
        let mut valor = patrimonio;
        for _ in 0..n_meses {
            valor = (valor + aporte_mensal) * rng.gauss(drift, sigma_m).exp();
        }
        finais.push(valor);
    }
    finais.sort_by(|a, b| a.total_cmp(b));
    let pct = |p: f64| -> f64 {
        let idx = ((p * n_sim as f64) as usize).min(n_sim - 1);
        (finais[idx] * 100.0).round() / 100.0
    };
    unsafe {
        let out = std::slice::from_raw_parts_mut(out_percentis, 3);
        out[0] = pct(0.10);
        out[1] = pct(0.50);
        out[2] = pct(0.90);
    }
    0
}

/// Fronteira eficiente via matriz de covariancia pre-computada (O(N^2) por simulacao).
/// rets_flat: row-major [n_ativos][n_amostras].
/// out_sharpe_stats / out_minvol_stats: [retorno_anualizado, volatilidade_anualizada, sharpe].
#[no_mangle]
pub extern "C" fn barsi_fronteira_eficiente(
    rets_flat: *const f64,
    n_ativos: i32,
    n_amostras: i32,
    periodos_ano: i32,
    simulacoes: i32,
    seed: u64,
    out_sharpe_weights: *mut f64,
    out_sharpe_stats: *mut f64,
    out_minvol_weights: *mut f64,
    out_minvol_stats: *mut f64,
) -> i32 {
    if rets_flat.is_null()
        || out_sharpe_weights.is_null()
        || out_sharpe_stats.is_null()
        || out_minvol_weights.is_null()
        || out_minvol_stats.is_null()
        || n_ativos < 2
        || n_amostras < 2
        || periodos_ano <= 0
        || simulacoes <= 0
    {
        return -1;
    }
    let na = n_ativos as usize;
    let nt = n_amostras as usize;
    let n_sim = simulacoes as usize;
    let pa = periodos_ano as f64;
    let Some(total_rets) = na.checked_mul(nt) else {
        return -1;
    };

    let rets = unsafe { std::slice::from_raw_parts(rets_flat, total_rets) };

    // 1. Pre-computa medias e matriz de covariancia amostral (denominador nt - 1)
    let mut means = vec![0.0; na];
    for i in 0..na {
        let row = &rets[i * nt..(i + 1) * nt];
        means[i] = row.iter().sum::<f64>() / nt as f64;
    }
    let mut cov = vec![0.0; na * na];
    let denom = (nt - 1) as f64;
    for i in 0..na {
        let ri = &rets[i * nt..(i + 1) * nt];
        for j in i..na {
            let rj = &rets[j * nt..(j + 1) * nt];
            let mut s = 0.0;
            for k in 0..nt {
                s += (ri[k] - means[i]) * (rj[k] - means[j]);
            }
            let c = s / denom;
            cov[i * na + j] = c;
            cov[j * na + i] = c;
        }
    }

    let mut rng = Rng::new(seed);
    let mut w = vec![0.0; na];
    let mut best_sharpe_w = vec![0.0; na];
    let mut best_minvol_w = vec![0.0; na];
    let mut best_sharpe_stats = [0.0; 3];
    let mut best_minvol_stats = [0.0; 3];
    let mut has_best_sharpe = false;
    let mut has_best_minvol = false;

    for _ in 0..n_sim {
        let mut soma = 0.0;
        for wi in w.iter_mut() {
            let v = rng.next_f64();
            *wi = v;
            soma += v;
        }
        for wi in w.iter_mut() {
            *wi /= soma;
        }

        let mut media_p = 0.0;
        for i in 0..na {
            media_p += w[i] * means[i];
        }
        let mut var_p = 0.0;
        for i in 0..na {
            let row = &cov[i * na..(i + 1) * na];
            let mut tmp = 0.0;
            for j in 0..na {
                tmp += w[j] * row[j];
            }
            var_p += w[i] * tmp;
        }

        let vol = var_p.max(0.0).sqrt() * pa.sqrt();
        let retorno = (1.0 + media_p).powf(pa) - 1.0;
        let sharpe = if vol > 0.0 {
            (retorno - 0.1075) / vol
        } else {
            0.0
        };
        let r_round = (retorno * 10_000.0).round() / 10_000.0;
        let v_round = (vol * 10_000.0).round() / 10_000.0;
        let s_round = (sharpe * 1_000.0).round() / 1_000.0;

        if !has_best_sharpe || s_round > best_sharpe_stats[2] {
            has_best_sharpe = true;
            best_sharpe_stats = [r_round, v_round, s_round];
            best_sharpe_w.copy_from_slice(&w);
        }
        if !has_best_minvol || v_round < best_minvol_stats[1] {
            has_best_minvol = true;
            best_minvol_stats = [r_round, v_round, s_round];
            best_minvol_w.copy_from_slice(&w);
        }
    }

    unsafe {
        std::slice::from_raw_parts_mut(out_sharpe_weights, na).copy_from_slice(&best_sharpe_w);
        std::slice::from_raw_parts_mut(out_sharpe_stats, 3).copy_from_slice(&best_sharpe_stats);
        std::slice::from_raw_parts_mut(out_minvol_weights, na).copy_from_slice(&best_minvol_w);
        std::slice::from_raw_parts_mut(out_minvol_stats, 3).copy_from_slice(&best_minvol_stats);
    }
    0
}

/// Simulacao theta x gamma do Market Maker.
/// out_stats (7 elementos): [preco_justo, premio, lucro_medio, desvio, pct_lucrativas, custo_hedge_medio, lucro_p10].
#[no_mangle]
pub extern "C" fn barsi_market_maker_sim(
    vol_implicita: f64,
    vol_realizada: f64,
    spot: f64,
    strike: f64,
    dias: i32,
    spread: f64,
    simulacoes: i32,
    seed: u64,
    custo_hedge_bps: f64,
    prob_gap_diaria: f64,
    gap_vol: f64,
    out_stats: *mut f64,
) -> i32 {
    if out_stats.is_null() || dias <= 0 || simulacoes <= 0 || vol_implicita <= 0.0 || spot <= 0.0
    {
        return -1;
    }
    let n_sim = simulacoes as usize;
    let n_dias = dias as usize;
    let mut rng = Rng::new(seed);
    let mut rng_gap = Rng::new(seed.wrapping_add(1));

    let tempo_total = dias as f64 / 252.0;
    let dt = tempo_total / dias as f64;
    let preco_justo = bs_call(spot, strike, tempo_total, vol_implicita, 0.0);
    let premio = preco_justo + spread * 0.5;
    let taxa_custo = custo_hedge_bps / 10_000.0;

    let var_diaria = vol_realizada * vol_realizada * dt;
    let var_gap_diaria = prob_gap_diaria * gap_vol * gap_vol;
    let var_difusao = (var_diaria - var_gap_diaria).max(var_diaria * 0.05);
    let desvio_difusao = var_difusao.sqrt();

    let mut lucros = Vec::with_capacity(n_sim);
    let mut custos = Vec::with_capacity(n_sim);

    for _ in 0..n_sim {
        let mut s = spot;
        let mut caixa = premio;
        let mut acoes = bs_delta(s, strike, tempo_total, vol_implicita, 0.0);
        let mut custo = taxa_custo * acoes * s;
        caixa -= acoes * s + custo;

        for dia in 1..=n_dias {
            let mut salto = 0.0;
            if prob_gap_diaria > 0.0 && rng_gap.next_f64() < prob_gap_diaria {
                salto = rng_gap.gauss(-0.5 * gap_vol * gap_vol, gap_vol);
            }
            s *= (rng.gauss(-0.5 * var_difusao, desvio_difusao) + salto).exp();
            let tempo_restante = (tempo_total - (dia as f64) * dt).max(0.0);
            let novo_delta = bs_delta(s, strike, tempo_restante, vol_implicita, 0.0);
            let negociado = (novo_delta - acoes).abs() * s;
            custo += taxa_custo * negociado;
            caixa -= (novo_delta - acoes) * s + taxa_custo * negociado;
            acoes = novo_delta;
        }

        custo += taxa_custo * acoes * s;
        caixa += acoes * s - (s - strike).max(0.0) - taxa_custo * acoes * s;
        lucros.push(caixa);
        custos.push(custo);
    }

    let media = lucros.iter().sum::<f64>() / n_sim as f64;
    let var = lucros.iter().map(|x| (x - media).powi(2)).sum::<f64>() / n_sim as f64;
    let desvio = var.sqrt();
    let pct_luc = lucros.iter().filter(|&&x| x > 0.0).count() as f64 / n_sim as f64;
    let custo_medio = custos.iter().sum::<f64>() / n_sim as f64;
    lucros.sort_by(|a, b| a.total_cmp(b));
    let p10 = lucros[(0.10 * (n_sim - 1) as f64) as usize];

    unsafe {
        let out = std::slice::from_raw_parts_mut(out_stats, 7);
        out[0] = (preco_justo * 100.0).round() / 100.0;
        out[1] = (premio * 100.0).round() / 100.0;
        out[2] = (media * 100.0).round() / 100.0;
        out[3] = (desvio * 100.0).round() / 100.0;
        out[4] = (pct_luc * 1000.0).round() / 1000.0;
        out[5] = (custo_medio * 100.0).round() / 100.0;
        out[6] = (p10 * 100.0).round() / 100.0;
    }
    0
}

#[inline]
fn c_factor(n: f64) -> f64 {
    const EULER_GAMMA: f64 = 0.5772_1566_4901_5329;
    if n <= 1.0 {
        0.0
    } else if n == 2.0 {
        1.0
    } else {
        2.0 * ((n - 1.0).ln() + EULER_GAMMA) - (2.0 * (n - 1.0) / n)
    }
}

/// Travessia de arvores Isolation Forest em zero-copy direto dos buffers NumPy.
/// Retorna anomaly score em [0, 1], ou f64::NAN se os argumentos forem invalidos.
#[no_mangle]
pub extern "C" fn barsi_iforest_score(
    features: *const f32,
    n_features: i32,
    children_left: *const i32,
    children_right: *const i32,
    feature_idx: *const i32,
    threshold: *const f32,
    n_node_samples: *const i32,
    n_trees: i32,
    max_nodes: i32,
    c_max_samples: f64,
) -> f64 {
    if features.is_null()
        || children_left.is_null()
        || children_right.is_null()
        || feature_idx.is_null()
        || threshold.is_null()
        || n_node_samples.is_null()
        || n_features <= 0
        || n_trees <= 0
        || max_nodes <= 0
        || c_max_samples <= 0.0
    {
        return f64::NAN;
    }
    let nf = n_features as usize;
    let nt = n_trees as usize;
    let mn = max_nodes as usize;
    let Some(total_nodes) = nt.checked_mul(mn) else {
        return f64::NAN;
    };

    unsafe {
        let feats_x = std::slice::from_raw_parts(features, nf);
        let cl = std::slice::from_raw_parts(children_left, total_nodes);
        let cr = std::slice::from_raw_parts(children_right, total_nodes);
        let fi = std::slice::from_raw_parts(feature_idx, total_nodes);
        let th = std::slice::from_raw_parts(threshold, total_nodes);
        let ns = std::slice::from_raw_parts(n_node_samples, total_nodes);

        let mut total_path = 0.0;
        for t in 0..nt {
            let base = t * mn;
            let mut node: usize = 0;
            let mut depth: usize = 0;
            while depth < mn {
                let left = cl[base + node];
                if left == -1 {
                    break;
                }
                let f = fi[base + node];
                if f < 0 || (f as usize) >= nf {
                    break;
                }
                let next = if feats_x[f as usize] <= th[base + node] {
                    left
                } else {
                    cr[base + node]
                };
                if next < 0 || (next as usize) >= mn {
                    break;
                }
                node = next as usize;
                depth += 1;
            }
            total_path += depth as f64 + c_factor(ns[base + node] as f64);
        }
        let mean_path = total_path / nt as f64;
        2.0_f64.powf(-mean_path / c_max_samples)
    }
}

/// Retornos simples como `quant_risco.retornos`: pula preco anterior <= 0.
fn retornos(precos: &[f64]) -> Vec<f64> {
    let mut out = Vec::with_capacity(precos.len().saturating_sub(1));
    for i in 1..precos.len() {
        if precos[i - 1] > 0.0 {
            out.push(precos[i] / precos[i - 1] - 1.0);
        }
    }
    out
}

fn media(xs: &[f64]) -> f64 {
    if xs.is_empty() {
        0.0
    } else {
        xs.iter().sum::<f64>() / xs.len() as f64
    }
}

fn desvio(xs: &[f64]) -> f64 {
    if xs.len() < 2 {
        return 0.0;
    }
    let m = media(xs);
    (xs.iter().map(|x| (x - m) * (x - m)).sum::<f64>() / (xs.len() - 1) as f64).sqrt()
}

/// Correlacao de Pearson dos retornos, mesma conta e ordem de soma do
/// Python (`quant_risco.correlacao`), arredondada como o `round()` dele.
fn correlacao_retornos(ra: &[f64], rb: &[f64]) -> f64 {
    let n = ra.len().min(rb.len());
    if n < 2 {
        return 0.0;
    }
    let ra = &ra[ra.len() - n..];
    let rb = &rb[rb.len() - n..];
    let (ma, mb) = (media(ra), media(rb));
    let num: f64 = ra.iter().zip(rb).map(|(a, b)| (a - ma) * (b - mb)).sum();
    let den = (ra.iter().map(|a| (a - ma) * (a - ma)).sum::<f64>()
        * rb.iter().map(|b| (b - mb) * (b - mb)).sum::<f64>())
    .sqrt();
    if den != 0.0 {
        crate::alocacao::round_py(num / den, 3)
    } else {
        0.0
    }
}

/// Pares de correlacao alinhados por data (medido na caixa em
/// 2027-01-01: 239 ms em Python para 10 ativos x 508 pregoes, o maior
/// resto em Python da tela /quant).
/// precos_flat: row-major [n_ativos][n_datas], NaN onde o ativo nao tem
/// pregao na data (uniao das datas, ordenada, montada no Python).
/// out_corr/out_amostras: um por par (i<j, ordem de combinations);
/// amostras = datas comuns - 1, ou -1 se abaixo de `minimo`.
#[no_mangle]
pub extern "C" fn barsi_pares_correlacao(
    precos_flat: *const f64,
    n_ativos: i32,
    n_datas: i32,
    minimo: i32,
    out_corr: *mut f64,
    out_amostras: *mut i32,
) -> i32 {
    if precos_flat.is_null()
        || out_corr.is_null()
        || out_amostras.is_null()
        || n_ativos < 2
        || n_datas < 1
        || minimo < 0
    {
        return -1;
    }
    let na = n_ativos as usize;
    let nd = n_datas as usize;
    let Some(total) = na.checked_mul(nd) else {
        return -1;
    };
    let precos = unsafe { std::slice::from_raw_parts(precos_flat, total) };
    let n_pares = na * (na - 1) / 2;
    let corr = unsafe { std::slice::from_raw_parts_mut(out_corr, n_pares) };
    let amostras = unsafe { std::slice::from_raw_parts_mut(out_amostras, n_pares) };
    let mut par = 0;
    let mut pa: Vec<f64> = Vec::with_capacity(nd);
    let mut pb: Vec<f64> = Vec::with_capacity(nd);
    for i in 0..na {
        for j in (i + 1)..na {
            pa.clear();
            pb.clear();
            let (ra, rb) = (&precos[i * nd..(i + 1) * nd], &precos[j * nd..(j + 1) * nd]);
            for d in 0..nd {
                if !ra[d].is_nan() && !rb[d].is_nan() {
                    pa.push(ra[d]);
                    pb.push(rb[d]);
                }
            }
            if (pa.len() as i32) < minimo {
                corr[par] = 0.0;
                amostras[par] = -1;
            } else {
                amostras[par] = pa.len() as i32 - 1;
                corr[par] = correlacao_retornos(&retornos(&pa), &retornos(&pb));
            }
            par += 1;
        }
    }
    0
}

/// Metricas de risco de uma serie (medido na caixa: 20 ms para os 10
/// ativos em Python; o Trade Score chama a mesma conta por ativo).
/// out: [amostras, retorno_anualizado, volatilidade_anualizada, sharpe,
/// drawdown_maximo, var95_periodo], arredondados como no Python.
/// amostras < 2: so out[0] vale, como o dict curto do Python.
#[no_mangle]
pub extern "C" fn barsi_metricas(
    precos: *const f64,
    n_precos: i32,
    periodos_ano: i32,
    taxa_livre_ano: f64,
    out: *mut f64,
) -> i32 {
    if precos.is_null() || out.is_null() || n_precos < 0 || periodos_ano <= 0 {
        return -1;
    }
    let precos = unsafe { std::slice::from_raw_parts(precos, n_precos as usize) };
    let r = retornos(precos);
    let out = unsafe { std::slice::from_raw_parts_mut(out, 6) };
    out[0] = r.len() as f64;
    if r.len() < 2 {
        return 0;
    }
    let pa = periodos_ano as f64;
    let vol = desvio(&r) * pa.sqrt();
    let retorno_ano = (1.0 + media(&r)).powf(pa) - 1.0;
    let sharpe = if vol > 0.0 {
        (retorno_ano - taxa_livre_ano) / vol
    } else {
        0.0
    };
    let (mut pico, mut dd_max) = (precos[0], 0.0_f64);
    for &p in precos {
        pico = pico.max(p);
        dd_max = dd_max.min(p / pico - 1.0);
    }
    let mut ordenados = r.clone();
    ordenados.sort_by(|a, b| a.total_cmp(b));
    let var95 = ordenados[((0.05 * ordenados.len() as f64) as usize).saturating_sub(1)];
    out[1] = crate::alocacao::round_py(retorno_ano, 4);
    out[2] = crate::alocacao::round_py(vol, 4);
    out[3] = crate::alocacao::round_py(sharpe, 3);
    out[4] = crate::alocacao::round_py(dd_max, 4);
    out[5] = crate::alocacao::round_py(var95, 4);
    0
}

/// K-Means por correlacao de retornos (medido na caixa: 85 ms em
/// Python para 10 ativos). Mesma conta do Python: z-score dos ultimos
/// n retornos comuns, distancia euclidiana, centroide = media dos
/// membros, desempate pelo menor indice. Os centroides iniciais sao os
/// indices que o `random.Random(seed).sample` do Python escolheu,
/// passados prontos para a paridade nao depender de replicar o PRNG.
/// precos_flat: series concatenadas; tamanhos: precos por ativo.
/// out_atrib: cluster (0..k-1) por ativo. Retorna -2 se historico
/// curto (n < 5), como o ramo de retorno vazio do Python.
#[no_mangle]
pub extern "C" fn barsi_clusterizar(
    precos_flat: *const f64,
    tamanhos: *const i32,
    n_ativos: i32,
    k: i32,
    max_iter: i32,
    centroides_idx: *const i32,
    out_atrib: *mut i32,
) -> i32 {
    if precos_flat.is_null()
        || tamanhos.is_null()
        || centroides_idx.is_null()
        || out_atrib.is_null()
        || n_ativos < 2
        || k < 1
        || k > n_ativos
        || max_iter < 0
    {
        return -1;
    }
    let na = n_ativos as usize;
    let k = k as usize;
    let tamanhos = unsafe { std::slice::from_raw_parts(tamanhos, na) };
    if tamanhos.iter().any(|&t| t < 0) {
        return -1;
    }
    let total: usize = tamanhos.iter().map(|&t| t as usize).sum();
    let precos = unsafe { std::slice::from_raw_parts(precos_flat, total) };
    let idx = unsafe { std::slice::from_raw_parts(centroides_idx, k) };
    if idx.iter().any(|&i| i < 0 || i as usize >= na) {
        return -1;
    }
    let mut rets: Vec<Vec<f64>> = Vec::with_capacity(na);
    let mut inicio = 0;
    for &t in tamanhos {
        let t = t as usize;
        rets.push(retornos(&precos[inicio..inicio + t]));
        inicio += t;
    }
    let n = rets.iter().map(|r| r.len()).min().unwrap_or(0);
    if n < 5 {
        return -2;
    }
    let vetores: Vec<Vec<f64>> = rets
        .iter()
        .map(|r| {
            let r = &r[r.len() - n..];
            let m = media(r);
            let sd = {
                let d = desvio(r);
                if d == 0.0 { 1.0 } else { d }
            };
            r.iter().map(|x| (x - m) / sd).collect()
        })
        .collect();
    let dist2 = |a: &[f64], b: &[f64]| -> f64 {
        a.iter().zip(b).map(|(x, y)| (x - y) * (x - y)).sum()
    };
    let mut centroides: Vec<Vec<f64>> =
        idx.iter().map(|&i| vetores[i as usize].clone()).collect();
    let mut atrib = vec![0_usize; na];
    for _ in 0..max_iter {
        let mut mudou = false;
        for t in 0..na {
            let mut melhor = 0;
            let mut melhor_d = dist2(&vetores[t], &centroides[0]);
            for c in 1..k {
                let d = dist2(&vetores[t], &centroides[c]);
                if d < melhor_d {
                    melhor_d = d;
                    melhor = c;
                }
            }
            if atrib[t] != melhor {
                atrib[t] = melhor;
                mudou = true;
            }
        }
        if !mudou {
            break;
        }
        for c in 0..k {
            let membros: Vec<&Vec<f64>> = (0..na)
                .filter(|&t| atrib[t] == c)
                .map(|t| &vetores[t])
                .collect();
            if !membros.is_empty() {
                centroides[c] = (0..n)
                    .map(|i| membros.iter().map(|m| m[i]).sum::<f64>() / membros.len() as f64)
                    .collect();
            }
        }
    }
    let out = unsafe { std::slice::from_raw_parts_mut(out_atrib, na) };
    for (o, &a) in out.iter_mut().zip(&atrib) {
        *o = a as i32;
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mlp_zero_eh_meio() {
        assert_eq!(
            mlp_forward(&[0.5; 8], &[0.0; 48], &[0.0; 6], &[0.0; 6], 0.0),
            0.5
        );
    }

    #[test]
    fn logistic_confere() {
        assert!((logistic(&[2.0, 1.0], &[1.0, -1.0], 0.0) - sigmoid(1.0)).abs() < 1e-12);
    }

    #[test]
    fn ffi_rejeita_ponteiros_nulos() {
        assert!(barsi_mlp_forward(
            std::ptr::null(),
            8,
            std::ptr::null(),
            std::ptr::null(),
            std::ptr::null(),
            0.0,
            6,
            std::ptr::null_mut(),
        )
        .is_nan());
        assert_eq!(
            barsi_monte_carlo(1000.0, 100.0, 12, 0.12, 0.18, 100, 42, std::ptr::null_mut()),
            -1
        );
    }

    #[test]
    fn monte_carlo_ordenado() {
        let mut out = [0.0; 3];
        let rc = barsi_monte_carlo(10_000.0, 500.0, 24, 0.12, 0.18, 1000, 42, out.as_mut_ptr());
        assert_eq!(rc, 0);
        assert!(out[0] < out[1] && out[1] < out[2]);
    }

    #[test]
    fn market_maker_sim_basico() {
        let mut out = [0.0; 7];
        let rc = barsi_market_maker_sim(
            0.20,
            0.16,
            100.0,
            100.0,
            30,
            0.20,
            500,
            42,
            0.0,
            0.0,
            0.0,
            out.as_mut_ptr(),
        );
        assert_eq!(rc, 0);
        assert!(out[0] > 0.0);
        assert!(out[2] > 0.0);
    }

    #[test]
    fn iforest_score_basico_e_bounds() {
        assert!(barsi_iforest_score(
            std::ptr::null(),
            7,
            std::ptr::null(),
            std::ptr::null(),
            std::ptr::null(),
            std::ptr::null(),
            std::ptr::null(),
            1,
            3,
            5.0,
        )
        .is_nan());

        // 1 arvore com 3 nos: raiz (feat 0 <= 5.0 -> 1 else 2), folhas 1 e 2
        let x = [10.0_f32, 0.0];
        let cl = [1, -1, -1];
        let cr = [2, -1, -1];
        let fi = [0, -2, -2];
        let th = [5.0_f32, 0.0, 0.0];
        let ns = [100, 90, 10];
        let score = barsi_iforest_score(
            x.as_ptr(),
            2,
            cl.as_ptr(),
            cr.as_ptr(),
            fi.as_ptr(),
            th.as_ptr(),
            ns.as_ptr(),
            1,
            3,
            c_factor(100.0),
        );
        assert!(score > 0.0 && score < 1.0);
    }
    #[test]
    fn pares_correlacao_alinha_por_nan() {
        // A sobe, B igual com buracos (NaN), C desce: A x B = 1.0.
        let mut flat = Vec::new();
        for i in 0..15 { flat.push(100.0 + i as f64); }
        for i in 0..15 { flat.push(if i % 3 == 0 { f64::NAN } else { 100.0 + i as f64 }); }
        for i in 0..15 { flat.push(200.0 - i as f64); }
        let (mut corr, mut amostras) = ([0.0; 3], [0; 3]);
        let rc = barsi_pares_correlacao(flat.as_ptr(), 3, 15, 10,
            corr.as_mut_ptr(), amostras.as_mut_ptr());
        assert_eq!(rc, 0);
        assert_eq!(corr[0], 1.0);
        assert_eq!(amostras[0], 9);
        assert_eq!(corr[1], 0.999);
        assert_eq!(corr[2], -0.987);
        // Amostra minima: par abaixo do minimo sai com amostras -1.
        let rc = barsi_pares_correlacao(flat.as_ptr(), 3, 15, 11,
            corr.as_mut_ptr(), amostras.as_mut_ptr());
        assert_eq!(rc, 0);
        assert_eq!(amostras[0], -1);
    }

    #[test]
    fn metricas_serie_crescente() {
        let precos: Vec<f64> = (0..253).map(|i| 100.0 * 1.01_f64.powi(i)).collect();
        let mut out = [0.0; 6];
        assert_eq!(barsi_metricas(precos.as_ptr(), 253, 252, 0.1075, out.as_mut_ptr()), 0);
        assert_eq!(out[0], 252.0);
        assert!(out[2] < 0.01 && out[4] == 0.0 && out[1] > 0.10);
    }

    #[test]
    fn clusterizar_separa_grupos() {
        // Dois grupos de 3 series com movimentos opostos.
        let mut flat = Vec::new();
        let mut tamanhos = Vec::new();
        for g in 0..2 {
            for _ in 0..3 {
                let mut p = 100.0;
                for i in 0..60 {
                    let sinal = if g == 0 { 1.0 } else { -1.0 };
                    p *= 1.0 + sinal * 0.01 * ((i % 5) as f64 - 2.0);
                    flat.push(p);
                }
                tamanhos.push(60);
            }
        }
        let idx = [0, 3];
        let mut atrib = [0; 6];
        let rc = barsi_clusterizar(flat.as_ptr(), tamanhos.as_ptr(), 6, 2, 25,
            idx.as_ptr(), atrib.as_mut_ptr());
        assert_eq!(rc, 0);
        assert!(atrib[0] == atrib[1] && atrib[1] == atrib[2]);
        assert!(atrib[3] == atrib[4] && atrib[4] == atrib[5]);
        assert_ne!(atrib[0], atrib[3]);
    }
}
