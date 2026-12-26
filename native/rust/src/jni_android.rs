//! Ponte JNI manual minima entre o app Android (Kotlin) e o motor de
//! alocacao em Rust. Sem UniFFI e sem crate `jni`: a unica funcao da
//! tabela JNI usada e `NewStringUTF` (indice 167 na
//! JNINativeInterface, fixo pela especificacao), chamada pelo ponteiro
//! da tabela que a JVM entrega em `env`.
//!
//! Contrato desta etapa (prova de conceito, sem rede nem dados reais):
//! o Kotlin chama `MotorRust.alocacaoExemplo()` e recebe um texto com
//! o resultado de `sugerir_alocacao` sobre candidatos de exemplo
//! embutidos aqui. Quando o snapshot real entrar, a entrada passa a
//! vir do Kotlin; a fronteira continua sendo texto/structs simples.

use std::ffi::CString;
use std::os::raw::{c_char, c_void};

use crate::alocacao::{sugerir_alocacao, Candidato, Parametros};

/// Roda o motor sobre candidatos ficticios, so para provar no aparelho
/// que o nucleo Rust esta vivo dentro do app. Nao sao dados reais nem
/// recomendacao: os tickers sao rotulos de exemplo.
pub fn alocacao_exemplo_texto() -> String {
    let candidatos = vec![
        Candidato::novo("EXEMPLO11", "papel", 10.00, 10.2, 12.0),
        Candidato::novo("EXEMPLO22", "tijolo", 95.00, 9.4, 8.0),
        Candidato::novo("EXEMPLO33", "energia", 40.00, 6.5, 15.0),
        Candidato::novo("EXEMPLO44", "bancos", 35.00, 6.3, 5.0),
    ];
    let resultado = sugerir_alocacao(750.0, &candidatos, &Parametros::default());

    let mut texto = String::from("Aporte de exemplo: R$ 750,00 (piso de DY 9%)\n");
    for s in &resultado.sugestoes {
        texto.push_str(&format!(
            "\n{}: {} cotas x R$ {:.2} = R$ {:.2} (DY {:.1}%)",
            s.ticker, s.cotas, s.preco, s.valor, s.dy
        ));
    }
    for e in &resultado.excluidos {
        texto.push_str(&format!("\n{}: fora - {}", e.ticker, e.motivos.join("; ")));
    }
    texto.push_str(&format!(
        "\n\nTotal alocado: R$ {:.2}\nCaixa restante: R$ {:.2}\nDY medio do aporte: {:.2}%\nRenda anual estimada: R$ {:.2}",
        resultado.total_alocado,
        resultado.caixa_restante,
        resultado.dy_medio_ponderado_aporte,
        resultado.renda_anual_estimada_aporte
    ));
    texto
}

type JNIEnv = *mut *const *const c_void;
type JObject = *mut c_void;
type JString = *mut c_void;
type NewStringUtf = unsafe extern "system" fn(JNIEnv, *const c_char) -> JString;

/// Indice de NewStringUTF na tabela JNINativeInterface (especificacao JNI).
const INDICE_NEW_STRING_UTF: usize = 167;

/// `external fun alocacaoExemplo(): String` em `br.barsi.app.MotorRust`.
/// O nome exportado segue a convencao JNI: Java_<pacote>_<classe>_<metodo>,
/// com pontos virando underscore. Se o Kotlin renomear pacote/classe/metodo,
/// este simbolo precisa acompanhar, senao a JVM nao encontra a funcao.
#[no_mangle]
pub extern "system" fn Java_br_barsi_app_MotorRust_alocacaoExemplo(
    env: JNIEnv,
    _thiz: JObject,
) -> JString {
    let texto = alocacao_exemplo_texto();
    let c_texto = match CString::new(texto) {
        Ok(c) => c,
        Err(_) => return std::ptr::null_mut(),
    };
    if env.is_null() {
        return std::ptr::null_mut();
    }
    // SAFETY: env e a tabela de funcoes da JVM; o indice 167 e
    // NewStringUTF pela especificacao. c_texto vive ate o fim da chamada
    // e a JVM copia os bytes para a String Java.
    unsafe {
        let tabela = *env;
        let funcao = *tabela.add(INDICE_NEW_STRING_UTF);
        let new_string_utf: NewStringUtf = std::mem::transmute(funcao);
        new_string_utf(env, c_texto.as_ptr())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exemplo_roda_o_motor_e_marca_como_exemplo() {
        let texto = alocacao_exemplo_texto();
        assert!(texto.contains("exemplo"));
        assert!(texto.contains("EXEMPLO11"));
        assert!(texto.contains("Total alocado"));
        // DY abaixo do piso de 9% fica fora, com motivo.
        assert!(texto.contains("EXEMPLO33: fora"));
    }
}
