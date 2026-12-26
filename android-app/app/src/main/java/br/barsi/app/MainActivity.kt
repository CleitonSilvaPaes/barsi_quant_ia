package br.barsi.app

import android.app.Activity
import android.os.Bundle
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/**
 * Tela unica da prova de conceito: mostra o resultado do motor de
 * alocacao Rust rodando no aparelho, sobre dados de exemplo.
 * Sem rede, sem login e sem dados reais nesta etapa.
 */
class MainActivity : Activity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val titulo = TextView(this).apply {
            text = "Barsi Quant IA — núcleo Rust no aparelho"
            textSize = 20f
            setPadding(48, 48, 48, 16)
        }
        val aviso = TextView(this).apply {
            text = "Dados de EXEMPLO embutidos, só para provar o motor. " +
                "Sem rede, sem login, sem a carteira real ainda."
            textSize = 14f
            setPadding(48, 0, 48, 24)
        }
        val resultado = TextView(this).apply {
            textSize = 16f
            setPadding(48, 0, 48, 48)
            text = try {
                MotorRust.alocacaoExemplo()
            } catch (e: UnsatisfiedLinkError) {
                "Biblioteca nativa não carregou: ${e.message}"
            }
        }

        val coluna = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(titulo)
            addView(aviso)
            addView(resultado)
        }
        setContentView(ScrollView(this).apply { addView(coluna) })
    }
}
