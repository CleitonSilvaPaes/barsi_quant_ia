"""Sincronizador de Custódia da Área do Investidor (B3) no PC -> TV Box.

Uso:
  1. Com arquivo já baixado da B3:
     python tools/sync_b3_custodia.py --file posicao_b3.xlsx --url http://127.0.0.1:8000

  2. Modo assistido com Playwright (abre o navegador no PC para você efetuar
     login e resolver eventual 2FA/CAPTCHA da B3, captura o download do .xlsx
     e envia automaticamente para a API da TV Box):
     python tools/sync_b3_custodia.py --browser --url https://seu-host-tvbox
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

import httpx


def upload_b3_xlsx(file_path: Path, base_url: str, username: str, password: str) -> dict:
    """Autentica na API Barsi e envia o arquivo .xlsx para /api/carteira/import-b3."""
    if not file_path.exists():
        raise FileNotFoundError(f"Arquivo não encontrado: {file_path}")

    base = base_url.rstrip("/")
    with httpx.Client(base_url=base, timeout=30.0, follow_redirects=True) as client:
        login_resp = client.post("/login", data={"username": username, "password": password})
        if login_resp.status_code >= 400:
            raise RuntimeError(f"Falha no login ({login_resp.status_code})")

        csrf = client.cookies.get("barsi_csrf", "")
        headers = {"X-CSRF-Token": csrf} if csrf else {}

        with open(file_path, "rb") as f:
            files = {
                "file": (
                    file_path.name,
                    f,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            }
            resp = client.post("/api/carteira/import-b3", files=files, headers=headers)
        resp.raise_for_status()
        return resp.json()


def download_via_playwright(out_dir: Path) -> Path | None:
    """Abre a Área do Investidor da B3 para login manual e captura o download .xlsx."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("[!] Playwright não instalado no ambiente. Use --file <caminho.xlsx>.")
        return None

    out_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()
        page.goto("https://www.investidor.b3.com.br/", timeout=60_000)
        print("[i] Faça login na Área do Investidor da B3 e exporte sua Posição (.xlsx).")
        print("[i] Aguardando download automático do arquivo .xlsx (até 5 minutos)...")
        try:
            with page.expect_download(timeout=300_000) as dl_info:
                dl = dl_info.value
                dest = out_dir / (dl.suggested_filename or "b3_custodia.xlsx")
                dl.save_as(str(dest))
                print(f"[✔] Arquivo capturado: {dest}")
                return dest
        finally:
            browser.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync B3 Custódia (.xlsx) -> Barsi Quant IA")
    parser.add_argument("--file", type=Path, help="Caminho do .xlsx exportado da B3")
    parser.add_argument("--browser", action="store_true", help="Abre B3 via Playwright para login assistido")
    parser.add_argument("--url", default=os.getenv("BARSI_API_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--user", default=os.getenv("BARSI_INITIAL_ADMIN_USER", "admin"))
    parser.add_argument("--password", default=os.getenv("BARSI_INITIAL_ADMIN_PASS", ""))
    args = parser.parse_args()

    target_file = args.file
    if args.browser and not target_file:
        target_file = download_via_playwright(Path("extratos/b3_downloads"))
    if not target_file:
        print("[!] Informe --file <caminho.xlsx> ou --browser.")
        return 1

    pwd = args.password or getpass.getpass(f"Senha Barsi ({args.user} @ {args.url}): ")
    res = upload_b3_xlsx(target_file, args.url, args.user, pwd)
    print(f"[✔] Custódia B3 sincronizada: {res}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
