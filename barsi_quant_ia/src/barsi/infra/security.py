"""Módulo de Criptografia, Hashing de Senhas e Tokens Seguros de Sessão."""
import os
import hmac
import hashlib
import json
import base64
import time
import struct
import secrets
import urllib.parse
from typing import Optional, Dict, Any, Tuple, List

# Sessao: 24h deslizantes com renovacao por uso e teto absoluto de
# 7 dias desde o login (auth_time). Token roubado e nao usado morre
# em 24h; uso diario renova sem novo login/2FA; aos 7 dias o login
# completo volta a ser exigido mesmo com uso continuo.
SESSION_TTL_SEC = 86400
SESSION_ABSOLUTE_SEC = 86400 * 7
SESSION_RENEW_WINDOW_SEC = 86400 // 2

def generate_totp_secret() -> str:
    """Gera um segredo Base32 criptograficamente seguro de 160 bits (20 bytes) para 2FA TOTP."""
    raw = secrets.token_bytes(20)
    return base64.b32encode(raw).decode("utf-8").rstrip("=")

def generate_totp_code(secret_b32: str, timestamp: Optional[int] = None, interval: int = 30) -> str:
    """Calcula o token TOTP RFC 6238 de 6 dígitos para o segredo fornecido."""
    if timestamp is None:
        timestamp = int(time.time())
    counter = int(timestamp // interval)
    
    # Corrige padding base32 se ausente
    secret_clean = secret_b32.strip().replace(" ", "").upper()
    pad_len = (8 - (len(secret_clean) % 8)) % 8
    secret_clean += "=" * pad_len
    key = base64.b32decode(secret_clean, casefold=True)
    
    # 8 bytes em big-endian
    msg = struct.pack(">Q", counter)
    h = hmac.new(key, msg, hashlib.sha1).digest()
    
    # Dynamic truncation (RFC 4226)
    offset = h[-1] & 0x0F
    code_int = struct.unpack(">I", h[offset:offset + 4])[0] & 0x7FFFFFFF
    return f"{code_int % 1_000_000:06d}"

def verify_totp_code(secret_b32: str, code: str, window: int = 1) -> bool:
    """Valida o código de 6 dígitos com janela de tolerância de +/- window intervalos (padrão 30s)."""
    if not secret_b32 or not code:
        return False
    code_clean = code.strip().replace(" ", "")
    if len(code_clean) != 6 or not code_clean.isdigit():
        return False
        
    now = int(time.time())
    for offset in range(-window, window + 1):
        expected = generate_totp_code(secret_b32, timestamp=now + (offset * 30))
        if hmac.compare_digest(code_clean, expected):
            return True
    return False

def get_totp_uri(secret_b32: str, username: str, issuer: str = "BarsiQuantIA") -> str:
    """Gera a URI otpauth:// padrão para aplicativos autenticadores (Google Authenticator, Authy, 1Password)."""
    encoded_issuer = urllib.parse.quote(issuer)
    encoded_user = urllib.parse.quote(username)
    label = f"{encoded_issuer}:{encoded_user}"
    return f"otpauth://totp/{label}?secret={secret_b32}&issuer={encoded_issuer}&algorithm=SHA1&digits=6&period=30"


def hash_password(plain_password: str) -> str:
    """Gera um hash criptográfico seguro usando PBKDF2-HMAC-SHA256 com Salt aleatório."""
    salt = os.urandom(16)
    iterations = 120_000
    derived = hashlib.pbkdf2_hmac("sha256", plain_password.encode("utf-8"), salt, iterations)
    salt_hex = salt.hex()
    hash_hex = derived.hex()
    return f"{salt_hex}${iterations}${hash_hex}"

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verifica se a senha em texto plano confere com o hash armazenado (protegido contra timing attacks)."""
    try:
        salt_hex, iter_str, expected_hash_hex = hashed_password.split("$")
        salt = bytes.fromhex(salt_hex)
        iterations = int(iter_str)
        derived = hashlib.pbkdf2_hmac("sha256", plain_password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(derived.hex(), expected_hash_hex)
    except Exception:
        return False

def generate_backup_codes_pair(count: int = 8) -> Tuple[List[str], List[str]]:
    """Gera códigos de recuperação únicos no formato xxxx-xxxx-xxxx e seus respectivos hashes seguros."""
    plain_codes: List[str] = []
    hashed_codes: List[str] = []
    for _ in range(count):
        raw = secrets.token_hex(6)
        code = f"{raw[0:4]}-{raw[4:8]}-{raw[8:12]}".lower()
        plain_codes.append(code)
        hashed_codes.append(hash_password(code))
    return plain_codes, hashed_codes

# Alias para compatibilidade retroativa
generate_backup_codes = generate_backup_codes_pair


def verify_backup_code(plain_code: str, hashed_codes: List[str]) -> Tuple[bool, List[str]]:
    """Valida se um código de backup corresponde a algum dos hashes salvos e o consome (timing-safe)."""
    if not plain_code or not hashed_codes:
        return False, hashed_codes
    clean = plain_code.strip().lower()
    matched = False
    remaining = []
    for h in hashed_codes:
        if verify_password(clean, h):
            matched = True
        else:
            remaining.append(h)
    return matched, (remaining if matched else hashed_codes)


def create_session_token(
    user_id: int,
    username: str,
    role: str,
    secret_key: str,
    expires_in_sec: int = SESSION_TTL_SEC,
    jti: Optional[str] = None,
    session_version: Optional[int] = None,
    auth_time: Optional[int] = None
) -> str:
    """Cria um token assinado criptograficamente com HMAC-SHA256 contendo ID, usuário, perfil, jti, versão e expiração."""
    if not jti:
        jti = secrets.token_hex(16)
    agora = int(time.time())
    auth_time = int(auth_time) if auth_time else agora
    # Nunca emite alem do teto absoluto desde o login original.
    exp = min(agora + expires_in_sec, auth_time + SESSION_ABSOLUTE_SEC)
    payload = {
        "uid": user_id,
        "user": username,
        "role": role,
        "jti": jti,
        "iat": agora,
        "auth_time": auth_time,
        "exp": exp
    }
    if session_version is not None:
        payload["sv"] = session_version
    payload_json = json.dumps(payload, separators=(',', ':')).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(payload_json).decode("utf-8").rstrip("=")
    
    signature = hmac.new(secret_key.encode("utf-8"), payload_b64.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{signature}"

def decode_session_token(token: str, secret_key: str) -> Optional[Dict[str, Any]]:
    """Valida a assinatura criptográfica e a data de expiração do token de sessão."""
    if not token or "." not in token:
        return None
    try:
        payload_b64, signature = token.split(".", 1)
        expected_sig = hmac.new(secret_key.encode("utf-8"), payload_b64.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected_sig):
            return None
        
        # Corrige padding base64
        padding = 4 - (len(payload_b64) % 4)
        if padding != 4:
            payload_b64 += "=" * padding
            
        payload_json = base64.urlsafe_b64decode(payload_b64).decode("utf-8")
        data = json.loads(payload_json)
        
        agora = time.time()
        if data.get("exp", 0) < agora:
            return None  # Token expirado
        auth_time = data.get("auth_time")
        if auth_time and agora - float(auth_time) > SESSION_ABSOLUTE_SEC:
            return None  # Teto absoluto desde o login, mesmo renovando

        return data
    except Exception:
        return None


def generate_random_csrf_token() -> str:
    """Gera um token CSRF criptograficamente aleatório e imprevisível de 32 bytes urlsafe."""
    return secrets.token_urlsafe(32)


def generate_csrf_token(session_token: Optional[str], secret_key: str) -> str:
    """Gera um CSRF token seguro via HMAC-SHA256 vinculado à sessão ou anônimo assinado."""
    if not session_token:
        raw = secrets.token_hex(16)
        sig = hmac.new(secret_key.encode("utf-8"), f"csrf_anon:{raw}".encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{raw}.{sig}"
    return hmac.new(
        secret_key.encode("utf-8"),
        f"csrf:{session_token}".encode("utf-8"),
        hashlib.sha256
    ).hexdigest()


def verify_csrf_token(
    csrf_token: Optional[str],
    session_token: Optional[str],
    secret_key: str,
    expected_session_csrf: Optional[str] = None,
    allow_legacy_hmac: bool = False,
) -> bool:
    """Valida o token CSRF comparando com o token de sessão armazenado ou com a assinatura HMAC (timing-safe)."""
    if not csrf_token:
        return False
    csrf_token = csrf_token.strip()
    try:
        # 1. Se há token CSRF persistido na sessão (Store canônico), ele é a única fonte válida.
        if expected_session_csrf and expected_session_csrf.strip():
            if hmac.compare_digest(csrf_token, expected_session_csrf.strip()):
                return True
            if not allow_legacy_hmac:
                return False

        # 2. Fallback para sessões antigas sem registro em session_csrf
        if session_token and secret_key:
            expected = generate_csrf_token(session_token, secret_key)
            if hmac.compare_digest(csrf_token, expected):
                return True

        # 3. Token anônimo pré-login
        if not session_token and secret_key:
            if "." not in csrf_token:
                return False
            raw, sig = csrf_token.split(".", 1)
            expected_sig = hmac.new(secret_key.encode("utf-8"), f"csrf_anon:{raw}".encode("utf-8"), hashlib.sha256).hexdigest()
            return hmac.compare_digest(sig, expected_sig)
    except Exception:
        return False
    return False


def create_2fa_pending_token(user_id: int, username: str, secret_key: str, expires_in_sec: int = 300) -> str:
    """Cria um token temporário assinado de 5 minutos para o segundo fator (TOTP) no fluxo GitHub-like."""
    payload = {
        "uid": user_id,
        "user": username,
        "type": "2fa_pending",
        "exp": int(time.time() + expires_in_sec)
    }
    payload_json = json.dumps(payload, separators=(',', ':')).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(payload_json).decode("utf-8").rstrip("=")
    sig = hmac.new(secret_key.encode("utf-8"), payload_b64.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{sig}"


def decode_2fa_pending_token(token: Optional[str], secret_key: str) -> Optional[Dict[str, Any]]:
    """Valida o token temporário de 2FA pendente."""
    if not token or "." not in token or not secret_key:
        return None
    try:
        payload_b64, signature = token.split(".", 1)
        expected_sig = hmac.new(secret_key.encode("utf-8"), payload_b64.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected_sig):
            return None
        padding = 4 - (len(payload_b64) % 4)
        if padding != 4:
            payload_b64 += "=" * padding
        data = json.loads(base64.urlsafe_b64decode(payload_b64).decode("utf-8"))
        if data.get("type") != "2fa_pending" or data.get("exp", 0) < time.time():
            return None
        return data
    except Exception:
        return None
