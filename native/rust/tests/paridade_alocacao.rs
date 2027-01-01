//! Paridade do motor de alocacao Rust contra o Python.
//!
//! Os vetores em paridade_vetores.txt sao gerados pelo Python
//! (gerar_vetores_paridade.py) e conferidos pelo pytest, para nao
//! ficarem velhos. Aqui o Rust roda os mesmos casos e compara a saida
//! campo a campo, sem tolerancia: dinheiro, score, DY medio e renda
//! sao valores ja arredondados nas duas linguagens e tem que bater
//! exatamente; motivos sao comparados como texto.

use barsi_core::alocacao::{sugerir_alocacao, Candidato, Parametros};

fn pf(s: &str) -> f64 {
    s.parse().expect("float do vetor")
}

#[test]
fn paridade_com_o_python() {
    let texto = include_str!("paridade_vetores.txt");
    let mut casos = 0usize;
    let mut linhas = texto.lines().filter(|l| !l.starts_with('#')).peekable();

    while let Some(linha) = linhas.next() {
        let campos: Vec<&str> = linha.split('|').collect();
        assert_eq!(campos[0], "CASO", "linha inesperada: {linha}");
        let nome = campos[1];
        let orcamento = pf(campos[2]);
        let params = Parametros {
            patrimonio_total: pf(campos[3]),
            max_por_ativo: pf(campos[4]),
            max_por_setor: pf(campos[5]),
            dy_minimo: pf(campos[6]),
            max_ativos: campos[7].parse().expect("max_ativos do vetor"),
        };

        let mut candidatos = Vec::new();
        let mut esperado: Option<Vec<&str>> = None;
        let mut sug_esp: Vec<Vec<&str>> = Vec::new();
        let mut exc_esp: Vec<Vec<&str>> = Vec::new();
        for linha in linhas.by_ref() {
            if linha == "FIM" {
                break;
            }
            let c: Vec<&str> = linha.split('|').collect();
            match c[0] {
                "CAND" => candidatos.push(Candidato {
                    ticker: c[1].to_string(),
                    setor: if c[2] == "-" {
                        None
                    } else {
                        Some(c[2].to_string())
                    },
                    preco: pf(c[3]),
                    dy: pf(c[4]),
                    margem_seguranca: pf(c[5]),
                    dss_score: pf(c[6]),
                    dss_veto: c[7] == "1",
                    valor_atual: pf(c[8]),
                    peso_alvo: if c[9] == "-" { None } else { Some(pf(c[9])) },
                }),
                "ESP" => esperado = Some(c),
                "SUG" => sug_esp.push(c),
                "EXC" => exc_esp.push(c),
                outro => panic!("caso {nome}: linha desconhecida {outro}"),
            }
        }

        let r = sugerir_alocacao(orcamento, &candidatos, &params);
        let esp = esperado.expect("ESP do caso");
        assert_eq!(r.total_alocado, pf(esp[1]), "caso {nome}: total_alocado");
        assert_eq!(r.caixa_restante, pf(esp[2]), "caso {nome}: caixa");
        assert_eq!(
            r.dy_medio_ponderado_aporte,
            pf(esp[3]),
            "caso {nome}: dy_medio"
        );
        assert_eq!(
            r.renda_anual_estimada_aporte,
            pf(esp[4]),
            "caso {nome}: renda"
        );
        let motivo = r.motivo.as_deref().unwrap_or("-");
        assert_eq!(motivo, esp[5], "caso {nome}: motivo geral");

        assert_eq!(
            r.sugestoes.len(),
            sug_esp.len(),
            "caso {nome}: n sugestoes"
        );
        for (s, e) in r.sugestoes.iter().zip(&sug_esp) {
            assert_eq!(s.ticker, e[1], "caso {nome}: ticker");
            assert_eq!(s.setor, e[2], "caso {nome}: setor");
            assert_eq!(s.cotas, e[3].parse::<i64>().unwrap(), "caso {nome}: cotas");
            assert_eq!(s.preco, pf(e[4]), "caso {nome}: preco");
            assert_eq!(s.valor, pf(e[5]), "caso {nome}: valor");
            assert_eq!(s.score, pf(e[6]), "caso {nome}: score");
            assert_eq!(s.dy, pf(e[7]), "caso {nome}: dy");
            assert_eq!(s.motivo, e[8], "caso {nome}: motivo da sugestao");
        }

        assert_eq!(r.excluidos.len(), exc_esp.len(), "caso {nome}: n excluidos");
        for (x, e) in r.excluidos.iter().zip(&exc_esp) {
            assert_eq!(x.ticker, e[1], "caso {nome}: excluido ticker");
            assert_eq!(x.motivos.join(";"), e[2], "caso {nome}: motivos exclusao");
        }
        casos += 1;
    }

    assert!(casos >= 200, "vetores demais de poucos: {casos}");
    println!("paridade ok em {casos} casos");
}
