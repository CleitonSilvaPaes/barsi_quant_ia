//! Motor de alocacao de aportes em Rust: porte fiel de
//! `barsi/domain/allocation.py` (etapa 1 do desenho do app em Rust).
//!
//! Mesma regra, sem redesenho: elegibilidade por piso de DY configuravel
//! (padrao 9%), margem >= 0, veto do DSS como entrada, tetos de 40% por
//! ativo e 50% por setor sobre o aporte, cotas inteiras, sobra em caixa
//! e motivo por sugestao/exclusao. O Python continua decidindo em
//! producao; este modulo existe para paridade verificavel e para o app.
//!
//! Sem dependencias externas: so a biblioteca padrao do Rust.

pub const MAX_POR_ATIVO: f64 = 0.40;
pub const MAX_POR_SETOR: f64 = 0.50;
pub const DY_MINIMO_APORTE: f64 = 9.0;

#[derive(Debug, Clone)]
pub struct Candidato {
    pub ticker: String,
    pub setor: Option<String>,
    pub preco: f64,
    pub dy: f64,
    pub margem_seguranca: f64,
    pub dss_score: f64,
    pub dss_veto: bool,
    pub valor_atual: f64,
    pub peso_alvo: Option<f64>,
}

impl Candidato {
    pub fn novo(ticker: &str, setor: &str, preco: f64, dy: f64, margem: f64) -> Self {
        Self {
            ticker: ticker.to_string(),
            setor: Some(setor.to_string()),
            preco,
            dy,
            margem_seguranca: margem,
            dss_score: 0.5,
            dss_veto: false,
            valor_atual: 0.0,
            peso_alvo: None,
        }
    }
}

#[derive(Debug, Clone)]
pub struct Parametros {
    pub patrimonio_total: f64,
    pub max_por_ativo: f64,
    pub max_por_setor: f64,
    pub dy_minimo: f64,
}

impl Default for Parametros {
    fn default() -> Self {
        Self {
            patrimonio_total: 0.0,
            max_por_ativo: MAX_POR_ATIVO,
            max_por_setor: MAX_POR_SETOR,
            dy_minimo: DY_MINIMO_APORTE,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct Sugestao {
    pub ticker: String,
    pub setor: String,
    pub cotas: i64,
    pub preco: f64,
    pub valor: f64,
    pub score: f64,
    pub dy: f64,
    pub motivo: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Excluido {
    pub ticker: String,
    pub motivos: Vec<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Resultado {
    pub sugestoes: Vec<Sugestao>,
    pub excluidos: Vec<Excluido>,
    pub total_alocado: f64,
    pub caixa_restante: f64,
    pub dy_minimo: f64,
    pub dy_medio_ponderado_aporte: f64,
    pub renda_anual_estimada_aporte: f64,
    /// Motivo geral quando nao ha sugestao (orcamento zerado / ninguem passa).
    pub motivo: Option<String>,
}

/// Arredonda como o `round()` do Python: metade para o par (banker's)
/// sobre o valor binario exato do f64, nao metade para longe de zero
/// como o `f64::round` do Rust. Escalar por 10^casas introduziria erro
/// proprio (0.59545 * 10000 cai exatamente em 5954.5 e arredondaria
/// para o par errado); formatar com precisao e reler usa o
/// arredondamento correto do valor binario, igual ao Python.
/// E o detalhe que mantem a paridade centavo a centavo.
fn round_py(x: f64, casas: u32) -> f64 {
    format!("{:.*}", casas as usize, x)
        .parse()
        .expect("numero formatado sempre relê")
}

/// Formata como o `:g` do Python para o piso de DY (9 -> "9", 6.5 -> "6.5").
fn fmt_g(x: f64) -> String {
    let s = format!("{x}");
    s
}

fn clamp(x: f64, lo: f64, hi: f64) -> f64 {
    x.max(lo).min(hi)
}

fn score(c: &Candidato, peso_atual: f64, peso_alvo: f64) -> f64 {
    let margem = clamp(c.margem_seguranca, 0.0, 100.0) / 100.0;
    let dy = clamp(c.dy, 0.0, 15.0) / 15.0;
    let dss = clamp(c.dss_score, 0.0, 1.0);
    let subponderacao = clamp(peso_alvo - peso_atual, 0.0, 0.30) / 0.30;
    round_py(
        0.35 * margem + 0.25 * dy + 0.25 * dss + 0.15 * subponderacao,
        4,
    )
}

struct Ranqueado<'a> {
    c: &'a Candidato,
    score: f64,
    peso_atual: f64,
    alvo: f64,
}

pub fn sugerir_alocacao(
    orcamento: f64,
    candidatos: &[Candidato],
    params: &Parametros,
) -> Resultado {
    if orcamento <= 0.0 {
        return Resultado {
            sugestoes: Vec::new(),
            excluidos: Vec::new(),
            total_alocado: 0.0,
            caixa_restante: round_py(orcamento, 2),
            dy_minimo: params.dy_minimo,
            dy_medio_ponderado_aporte: 0.0,
            renda_anual_estimada_aporte: 0.0,
            motivo: Some("orcamento zerado".to_string()),
        };
    }

    let mut elegiveis: Vec<&Candidato> = Vec::new();
    let mut excluidos: Vec<Excluido> = Vec::new();
    for c in candidatos {
        let mut motivos = Vec::new();
        if c.dy < params.dy_minimo {
            motivos.push(format!(
                "DY < {}% (piso do aporte)",
                fmt_g(params.dy_minimo)
            ));
        }
        if c.margem_seguranca < 0.0 {
            motivos.push("acima do preco teto".to_string());
        }
        if c.dss_veto {
            motivos.push("veto DSS".to_string());
        }
        if c.preco <= 0.0 {
            motivos.push("sem preco".to_string());
        }
        if motivos.is_empty() {
            elegiveis.push(c);
        } else {
            excluidos.push(Excluido {
                ticker: c.ticker.clone(),
                motivos,
            });
        }
    }

    if elegiveis.is_empty() {
        return Resultado {
            sugestoes: Vec::new(),
            excluidos,
            total_alocado: 0.0,
            caixa_restante: round_py(orcamento, 2),
            dy_minimo: params.dy_minimo,
            dy_medio_ponderado_aporte: 0.0,
            renda_anual_estimada_aporte: 0.0,
            motivo: Some("nenhum candidato passa nas regras Barsi/DSS".to_string()),
        };
    }

    let peso_padrao = 1.0 / elegiveis.len() as f64;
    let mut ranqueados: Vec<Ranqueado> = elegiveis
        .iter()
        .map(|c| {
            let peso_atual = if params.patrimonio_total > 0.0 {
                c.valor_atual / params.patrimonio_total
            } else {
                0.0
            };
            let peso_alvo = c.peso_alvo.unwrap_or(peso_padrao);
            Ranqueado {
                c,
                score: score(c, peso_atual, peso_alvo),
                peso_atual,
                alvo: 0.0,
            }
        })
        .collect();
    // sort_by e estavel, como o sort do Python: empate mantem a ordem.
    ranqueados.sort_by(|a, b| b.score.partial_cmp(&a.score).unwrap());

    let mut restante = orcamento;
    let mut gasto_setor: Vec<(String, f64)> = Vec::new();
    let mut sugestoes: Vec<Sugestao> = Vec::new();
    let soma_scores: f64 = ranqueados.iter().map(|r| r.score).sum();
    let soma_scores = if soma_scores == 0.0 { 1.0 } else { soma_scores };
    for r in ranqueados.iter_mut() {
        r.alvo = (orcamento * r.score / soma_scores).min(orcamento * params.max_por_ativo);
    }

    for passada in 0..2 {
        for r in ranqueados.iter() {
            if restante <= 0.0 {
                break;
            }
            let preco = r.c.preco;
            let setor = r
                .c
                .setor
                .clone()
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| "sem_setor".to_string());
            let teto_ativo = orcamento * params.max_por_ativo;
            let gasto = gasto_setor
                .iter()
                .find(|(s, _)| *s == setor)
                .map(|(_, v)| *v)
                .unwrap_or(0.0);
            let teto_setor = orcamento * params.max_por_setor - gasto;
            let ja_idx = sugestoes.iter().position(|s| s.ticker == r.c.ticker);
            let ja_gasto = ja_idx.map(|i| sugestoes[i].valor).unwrap_or(0.0);
            let limite = if passada == 0 { r.alvo } else { teto_ativo };
            let disponivel = restante.min(limite - ja_gasto).min(teto_setor);
            let cotas = (disponivel / preco).floor() as i64;
            if cotas <= 0 {
                continue;
            }
            let valor = round_py(cotas as f64 * preco, 2);
            restante = round_py(restante - valor, 2);
            match gasto_setor.iter_mut().find(|(s, _)| *s == setor) {
                Some((_, v)) => *v += valor,
                None => gasto_setor.push((setor.clone(), valor)),
            }
            if let Some(i) = ja_idx {
                sugestoes[i].cotas += cotas;
                sugestoes[i].valor = round_py(sugestoes[i].valor + valor, 2);
            } else {
                sugestoes.push(Sugestao {
                    ticker: r.c.ticker.clone(),
                    setor,
                    cotas,
                    preco,
                    valor,
                    score: r.score,
                    dy: r.c.dy,
                    motivo: format!(
                        "margem {:.0}%, DY {:.1}%, DSS {:.0}%, peso atual {:.0}%",
                        r.c.margem_seguranca,
                        r.c.dy,
                        r.c.dss_score * 100.0,
                        r.peso_atual * 100.0
                    ),
                });
            }
        }
    }

    sugestoes.sort_by(|a, b| b.valor.partial_cmp(&a.valor).unwrap());
    let total_alocado = round_py(orcamento - restante, 2);
    let dy_medio = if total_alocado > 0.0 {
        round_py(
            sugestoes.iter().map(|s| s.valor * s.dy).sum::<f64>() / total_alocado,
            2,
        )
    } else {
        0.0
    };
    Resultado {
        sugestoes,
        excluidos,
        total_alocado,
        caixa_restante: round_py(restante, 2),
        dy_minimo: params.dy_minimo,
        dy_medio_ponderado_aporte: dy_medio,
        renda_anual_estimada_aporte: round_py(total_alocado * dy_medio / 100.0, 2),
        motivo: None,
    }
}
