"""
Fake REST API — simula um backend real com autenticação JWT e CRUD de clientes.

Endpoints:
  POST /auth/login      → valida credenciais, emite JWT
  GET  /auth/me         → retorna dados do usuário autenticado
  GET  /clients         → lista clientes (requer auth)
  GET  /clients/{id}    → detalhe de um cliente (requer auth)
  GET  /health          → health check
"""

import os
import time

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from pydantic import BaseModel

# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------
JWT_SECRET  = os.environ.get("JWT_SECRET", "fake-api-jwt-secret")
JWT_TTL     = int(os.environ.get("JWT_TTL", "3600"))
ALGORITHM   = "HS256"

# ---------------------------------------------------------------------------
# Dados fake
# ---------------------------------------------------------------------------
FAKE_USERS = {
    "admin":   {"password": "admin123",  "role": "admin",  "name": "Administrador"},
    "marcelo": {"password": "senha456",  "role": "user",   "name": "Marcelo"},
    "ana":     {"password": "ana789",    "role": "user",   "name": "Ana Silva"},
}

FAKE_CLIENTS = [
    {"id": 1, "nome": "Empresa Alpha Ltda",  "cnpj": "11.222.333/0001-44", "status": "ativo",   "email": "contato@alpha.com.br"},
    {"id": 2, "nome": "Beta Sistemas S.A.",  "cnpj": "55.666.777/0001-88", "status": "ativo",   "email": "contato@beta.com.br"},
    {"id": 3, "nome": "Gamma Consultoria",   "cnpj": "99.000.111/0001-22", "status": "inativo", "email": "contato@gamma.com.br"},
    {"id": 4, "nome": "Delta Tech ME",       "cnpj": "33.444.555/0001-66", "status": "ativo",   "email": "contato@delta.com.br"},
    {"id": 5, "nome": "Epsilon Logistica",   "cnpj": "77.888.999/0001-00", "status": "ativo",   "email": "contato@epsilon.com.br"},
]

# ---------------------------------------------------------------------------
# Modelos
# ---------------------------------------------------------------------------
class LoginRequest(BaseModel):
    username: str
    password: str

class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    username: str
    role: str

# ---------------------------------------------------------------------------
# JWT helpers
# ---------------------------------------------------------------------------
def create_token(username: str, role: str) -> str:
    payload = {
        "sub": username,
        "role": role,
        "iat": int(time.time()),
        "exp": int(time.time()) + JWT_TTL,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[ALGORITHM])
    except JWTError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Token inválido ou expirado: {e}",
            headers={"WWW-Authenticate": "Bearer"},
        )

# ---------------------------------------------------------------------------
# Dependência de autenticação
# ---------------------------------------------------------------------------
bearer_scheme = HTTPBearer()

def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme)) -> dict:
    claims = decode_token(credentials.credentials)
    username = claims.get("sub")
    if not username or username not in FAKE_USERS:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Usuário não encontrado")
    return {**FAKE_USERS[username], "username": username, "exp": claims["exp"]}

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
app = FastAPI(title="Fake REST API", version="1.0.0")


@app.get("/health")
def health():
    return {"status": "ok", "service": "fake-api"}


@app.post("/auth/login", response_model=LoginResponse)
def login(body: LoginRequest):
    user = FAKE_USERS.get(body.username)
    if not user or user["password"] != body.password:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Credenciais inválidas")

    token = create_token(body.username, user["role"])
    return LoginResponse(
        access_token=token,
        expires_in=JWT_TTL,
        username=body.username,
        role=user["role"],
    )


@app.get("/auth/me")
def me(current_user: dict = Depends(get_current_user)):
    expira_em = int(current_user["exp"] - time.time())
    return {
        "username": current_user["username"],
        "name":     current_user["name"],
        "role":     current_user["role"],
        "expires_in": expira_em,
    }


@app.get("/clients")
def list_clients(status: str | None = None, current_user: dict = Depends(get_current_user)):
    clients = FAKE_CLIENTS
    if status:
        clients = [c for c in clients if c["status"] == status]
    return {"data": clients, "total": len(clients), "requested_by": current_user["username"]}


@app.get("/clients/{client_id}")
def get_client(client_id: int, current_user: dict = Depends(get_current_user)):
    client = next((c for c in FAKE_CLIENTS if c["id"] == client_id), None)
    if not client:
        raise HTTPException(status_code=404, detail=f"Cliente {client_id} não encontrado")
    return client
