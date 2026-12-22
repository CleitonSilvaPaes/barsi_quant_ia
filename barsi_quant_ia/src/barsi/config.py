"""Configuração da aplicação via pydantic-settings."""
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, PrivateAttr, field_validator, model_validator
from typing import Literal, Union, Any, List
import os
import secrets

class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "barsi_quant_ia/.env", os.path.join(os.path.dirname(__file__), "../../../.env")),
        env_file_encoding="utf-8",
        env_prefix="BARSI_",
        extra="ignore"
    )

    # Runtime & Segurança (Zero senhas em código - carregamento 100% via .env ou banco)
    env: str = "production"
    log_level: str = "INFO"
    api_port: int = 8000
    api_host: str = "0.0.0.0"
    api_bearer_token: str = Field(default_factory=lambda: os.getenv("BARSI_API_BEARER_TOKEN", ""))
    notif_token: str = Field(default_factory=lambda: os.getenv("BARSI_NOTIF_TOKEN", ""))
    secret_key: str = Field(default_factory=lambda: os.getenv("BARSI_SECRET_KEY") or "")
    strict_secret_key: bool = Field(default_factory=lambda: os.getenv("BARSI_STRICT_SECRET_KEY", "false").lower() in ("true", "1", "yes"))
    _secret_key_ephemeral: bool = PrivateAttr(default=False)

    @property
    def secret_key_is_ephemeral(self) -> bool:
        return self._secret_key_ephemeral

    @field_validator("api_bearer_token", mode="after")
    @classmethod
    def _validate_bearer_token(cls, v: str) -> str:
        clean = (v or "").strip()
        if clean and len(clean) < 24:
            raise ValueError(
                "BARSI_API_BEARER_TOKEN deve ter ao menos 24 caracteres quando definido. "
                "Gere com: python -c \"import secrets; print(secrets.token_urlsafe(36))\""
            )
        return clean

    @model_validator(mode="after")
    def _validate_or_init_secret_key(self) -> "Settings":
        clean = (self.secret_key or "").strip()
        if not clean:
            if self.strict_secret_key:
                raise ValueError(
                    "BARSI_SECRET_KEY obrigatória (>=32 chars) quando BARSI_STRICT_SECRET_KEY=true. "
                    "Gere com: python -c \"import secrets; print(secrets.token_urlsafe(48))\""
                )
            self.secret_key = secrets.token_urlsafe(48)
            self._secret_key_ephemeral = True
        elif len(clean) < 32:
            raise ValueError(
                "BARSI_SECRET_KEY muito curta (<32 caracteres). "
                "Gere com: python -c \"import secrets; print(secrets.token_urlsafe(48))\""
            )
        else:
            self.secret_key = clean
            self._secret_key_ephemeral = False
        return self
    csrf_enabled: bool = Field(default_factory=lambda: os.getenv("BARSI_CSRF_ENABLED", "true").lower() in ("true", "1", "yes"))
    google_client_id: str = Field(default_factory=lambda: os.getenv("BARSI_GOOGLE_CLIENT_ID", ""))
    google_client_secret: str = Field(default_factory=lambda: os.getenv("BARSI_GOOGLE_CLIENT_SECRET", ""))
    google_redirect_uri: str = Field(default_factory=lambda: os.getenv("BARSI_GOOGLE_REDIRECT_URI", ""))
    initial_admin_user: str = Field(default_factory=lambda: os.getenv("BARSI_INITIAL_ADMIN_USER", ""))
    initial_admin_pass: str = Field(default_factory=lambda: os.getenv("BARSI_INITIAL_ADMIN_PASS", ""))
    titular_nomes: Union[List[str], str] = Field(default_factory=list)
    familiar_keywords: Union[List[str], str] = Field(default_factory=list)

    @field_validator("titular_nomes", "familiar_keywords", mode="after")
    @classmethod
    def _parse_list_or_str(cls, v: Any) -> List[str]:
        if isinstance(v, str):
            return [x.strip().upper() for x in v.split(",") if x.strip()]
        if isinstance(v, (list, tuple)):
            return [str(x).strip().upper() for x in v if str(x).strip()]
        return []

    # Conexão TV Box SSH (Zero credenciais ou caminhos de usuário hardcoded)
    tvbox_ip: str = Field(default_factory=lambda: os.getenv("BARSI_TVBOX_IP", ""))
    tvbox_user: str = Field(default_factory=lambda: os.getenv("BARSI_TVBOX_USER", ""))
    tvbox_pass: str = Field(default_factory=lambda: os.getenv("BARSI_TVBOX_PASS", ""))
    tvbox_home: str = Field(default_factory=lambda: os.getenv("BARSI_TVBOX_HOME", ""))
    tvbox_ssh_key_path: str = Field(default_factory=lambda: os.getenv("BARSI_TVBOX_SSH_KEY_PATH", ""))
    tvbox_known_hosts_path: str = Field(default_factory=lambda: os.getenv("BARSI_TVBOX_KNOWN_HOSTS", ""))
    tvbox_strict_host_key: bool = Field(default_factory=lambda: os.getenv("BARSI_TVBOX_STRICT_HOST_KEY", "true").lower() in ("true", "1", "yes"))

    # Limites de descompactação segura de pacotes ZIP (proteção contra exaustão de memória)
    zip_max_entries: int = 50
    zip_max_single_file_bytes: int = 20 * 1024 * 1024
    zip_max_total_uncompressed_bytes: int = 50 * 1024 * 1024

    # Regras e Parâmetros Quantitativos (Sem magic numbers)
    max_plausible_dy: float = Field(default_factory=lambda: float(os.getenv("BARSI_MAX_PLAUSIBLE_DY", "0.35")))
    div_growth_projection_rate: float = Field(default_factory=lambda: float(os.getenv("BARSI_DIV_GROWTH_PROJECTION_RATE", "0.15")))

    # Restrições de Concorrência e Hardware (TV Box)
    max_concurrency: int = 3
    cache_dir: str = "./cache"
    sqlite_db_path: str = "./memory/barsi_memory.db"

    @property
    def memory_dir(self) -> str:
        return os.path.dirname(self.sqlite_db_path) or "./memory"

    sheets_cache_ttl_sec: float = Field(default_factory=lambda: float(os.getenv("BARSI_SHEETS_CACHE_TTL_SEC", "60.0")))

    # Anomaly Detection OFX (Sprint ML-1) — sem magic numbers no código (.rules § 7)
    anomaly_default_threshold: float = 0.58
    anomaly_threshold_min: float = 0.50
    anomaly_threshold_max: float = 0.72
    anomaly_severity_alta: float = 0.70
    anomaly_high_value_amount: float = 10000.0
    anomaly_high_value_score: float = 0.54
    anomaly_explain_value_threshold: float = 3000.0
    anomaly_explain_pattern_score: float = 0.65
    anomaly_contamination: float = 0.05
    anomaly_n_estimators: int = 100

    # Providers
    market_provider: Literal["yfinance", "brapi", "cached"] = "yfinance"
    brapi_token: str = ""

    news_provider: Literal["rss", "stub"] = "rss"

    ai_provider: Literal["rule_engine", "ollama_remote", "openai_compatible"] = "rule_engine"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "gemma2:2b"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"

    # Google Sheets
    sheets_provider: Literal["gspread", "xlsx_fallback"] = "gspread"
    sheets_spreadsheet_id: str = ""
    sheets_credentials_json: str = "./credentials.json"
    local_xlsx_path: str = "carteira_barsi_quant_ia.xlsx"

    # Cloudflare R2 Mirror
    r2_enabled: bool = False
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket_name: str = "barsi-history"

    # Alertas Proativos (Telegram)
    telegram_alerts_enabled: bool = False
    telegram_bot_token: str = Field(default_factory=lambda: os.getenv("BARSI_TELEGRAM_BOT_TOKEN", ""))
    telegram_chat_id: str = Field(default_factory=lambda: os.getenv("BARSI_TELEGRAM_CHAT_ID", ""))
    telegram_webhook_secret: str = Field(default_factory=lambda: os.getenv("BARSI_TELEGRAM_WEBHOOK_SECRET", ""))

    # Alertas Proativos (WhatsApp)
    whatsapp_alerts_enabled: bool = False
    whatsapp_provider: Literal["callmebot", "evolution"] = "callmebot"
    whatsapp_phone: str = Field(default_factory=lambda: os.getenv("BARSI_WHATSAPP_PHONE", ""))
    whatsapp_apikey: str = Field(default_factory=lambda: os.getenv("BARSI_WHATSAPP_APIKEY", ""))
    whatsapp_evolution_url: str = Field(default_factory=lambda: os.getenv("BARSI_WHATSAPP_EVOLUTION_URL", "http://localhost:8080"))
    whatsapp_evolution_instance: str = Field(default_factory=lambda: os.getenv("BARSI_WHATSAPP_EVOLUTION_INSTANCE", "barsi"))

settings = Settings()

