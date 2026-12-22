#!/usr/bin/env bash
# ==============================================================================
# SCRIPT DE INSTALAÇÃO E CONFIGURAÇÃO IDEMPOTENTE PARA TV BOX (ARM64)
# Hardware: Amlogic S905W / Debian ComPSTEAM
# ==============================================================================
set -euo pipefail

echo "=========================================================="
echo "   INICIANDO INSTALAÇÃO DO SISTEMA BARSI NA TV BOX        "
echo "=========================================================="

# 1. Dependências mínimas de SO
echo "[1/6] Atualizando pacotes e instalando dependências essenciais..."
sudo apt update
sudo apt install -y python3 python3-venv python3-pip curl git cron jq sqlite3

# 2. Configuração inteligente de Memória Swap / ZRAM (protege SD card em placas com pouca RAM)
echo "[2/6] Verificando memória RAM e Swap..."
RAM_MB=$(free -m | awk '/^Mem:/{print $2}')
if [ "${RAM_MB:-2048}" -lt 1500 ]; then
    echo "⚠️ RAM física baixa detectada (${RAM_MB}MB). Priorizando swap comprimido em RAM (zram-tools) para preservar o SD/eMMC..."
    sudo apt install -y zram-tools || true
fi
if [ ! -f /swapfile ] && ! swapon --show | grep -q "zram"; then
    SWAP_SIZE="1G"
    if [ "${RAM_MB:-2048}" -ge 1500 ]; then
        SWAP_SIZE="2G"
    fi
    echo "Criando swapfile de ${SWAP_SIZE} para estabilidade..."
    sudo fallocate -l "$SWAP_SIZE" /swapfile
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
    sudo swapon /swapfile
    grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw,pri=10 0 0' | sudo tee -a /etc/fstab
    echo "Swap configurada com sucesso!"
else
    echo "Swapfile ou ZRAM já ativo. Mantendo."
fi

# 3. Desativar Interface Gráfica para liberar 250MB de RAM (se estiver ativa)
CURRENT_TARGET=$(systemctl get-default)
if [ "$CURRENT_TARGET" = "graphical.target" ]; then
    echo "[3/6] Desativando interface gráfica (liberando ~250MB de RAM)..."
    sudo systemctl set-default multi-user.target
fi

# 4. Instalar Cloudflare Tunnel (cloudflared arm64) se não existir
if ! command -v cloudflared &> /dev/null; then
    echo "[4/6] Instalando Cloudflare Tunnel (cloudflared arm64)..."
    curl -L --output /tmp/cloudflared.deb https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64.deb
    sudo dpkg -i /tmp/cloudflared.deb
    rm -f /tmp/cloudflared.deb
    echo "Cloudflared instalado!"
fi

# 5. Criar ambiente virtual Python e instalar pacote
USER_NAME="${BARSI_TVBOX_USER:-$USER}"
APP_DIR="${BARSI_TVBOX_HOME:-/home/$USER_NAME/barsi_quant_ia}"
echo "[5/6] Configurando aplicação em $APP_DIR para usuário $USER_NAME..."
sudo mkdir -p "$APP_DIR"
sudo chown -R "$USER_NAME:$USER_NAME" "$APP_DIR"

if [ ! -d "$APP_DIR/.venv" ]; then
    python3 -m venv "$APP_DIR/.venv"
fi

"$APP_DIR/.venv/bin/pip" install --upgrade pip
"$APP_DIR/.venv/bin/pip" install -e "$APP_DIR"

# 6. Criar e habilitar serviço systemd
echo "[6/6] Configurando Systemd Service e Timer..."
cat << EOF | sudo tee /etc/systemd/system/barsi.service
[Unit]
Description=Sistema Previdenciario Barsi API & Worker
After=network.target

[Service]
Type=simple
User=${USER_NAME}
WorkingDirectory=${APP_DIR}
ExecStart=${APP_DIR}/.venv/bin/python -m barsi api --port 8000
Restart=always
RestartSec=10
EnvironmentFile=${APP_DIR}/.env
MemoryHigh=300M
MemoryMax=400M

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now barsi.service

echo "=========================================================="
echo "   INSTALAÇÃO CONCLUÍDA COM SUCESSO!                     "
echo "   Verifique a saúde com: curl http://localhost:8000/health"
echo "=========================================================="

