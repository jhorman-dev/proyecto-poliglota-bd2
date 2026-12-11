"""
Capa de configuración centralizada del Orquestador Políglota Multi-Agente.

Carga las variables de entorno desde `.env` (sin exponer credenciales reales en
el código fuente), define las conexiones a los 5 motores Docker y mantiene los
patrones léxicos ponderados para distinguir estrictamente MySQL vs. PostgreSQL.
"""

import os
from pathlib import Path
from typing import Dict, List, Literal, Tuple

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(dotenv_path=BASE_DIR / ".env")

Dialecto = Literal["mysql", "postgres"]

# ==============================================================================
# CONFIGURACIÓN DE GEMINI Y LÍMITES DEL PIPELINE
# ==============================================================================
MODELO_GEMINI: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
MODELOS_GEMINI_FALLBACK: List[str] = [
    MODELO_GEMINI,
    "gemini-3.5-flash",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
]
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()

MAX_REINTENTOS_AGENTE: int = 3
MIN_REGISTROS_TABLA: int = 1
MAX_REGISTROS_TABLA: int = 50
DEFAULT_REGISTROS_TABLA: int = 5

# ==============================================================================
# CREDENCIALES DE CONTENEDORES DOCKER (coinciden con docker-compose.yml)
# ==============================================================================
SQL_CONFIG: Dict[str, Dict[str, object]] = {
    "postgres": {
        "host": os.getenv("PG_HOST", "127.0.0.1"),
        "port": int(os.getenv("PG_PORT", "5433")),
        "user": os.getenv("PG_USER", "admin"),
        "password": os.getenv("PG_PASSWORD", "secret"),
        "dbname": os.getenv("PG_DB", "sandbox"),
    },
    "mysql": {
        "host": os.getenv("MYSQL_HOST", "127.0.0.1"),
        "port": int(os.getenv("MYSQL_PORT", "3307")),
        "user": os.getenv("MYSQL_USER", "root"),
        "password": os.getenv("MYSQL_PASSWORD", "secret"),
        "database": os.getenv("MYSQL_DB", "sandbox"),
    },
}

MONGO_URI: str = os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017/")
MONGO_DB: str = os.getenv("MONGO_DB", "migracion_poliglota")

CASSANDRA_CONTAINER: str = os.getenv("CASSANDRA_CONTAINER", "cassandra_destino")
CASSANDRA_KEYSPACE: str = os.getenv("CASSANDRA_KEYSPACE", "migracion_poliglota")

NEO4J_URI: str = os.getenv("NEO4J_URI", "bolt://127.0.0.1:7687")
NEO4J_BROWSER_URL: str = os.getenv("NEO4J_BROWSER_URL", "http://localhost:7474")
NEO4J_AUTH: Tuple[str, str] = (
    os.getenv("NEO4J_USER", "neo4j"),
    os.getenv("NEO4J_PASSWORD", "secret123"),
)

# ==============================================================================
# PATRONES LÉXICOS PONDERADOS PARA DETECCIÓN ESTRICTA DE DIALECTO
# Formato: (expresión_regular, peso, etiqueta_descriptiva)
# ==============================================================================
PATRONES_MYSQL: List[Tuple[str, int, str]] = [
    (r"`[a-zA-Z_][a-zA-Z0-9_$]*`", 5, "identificador con backticks"),
    (r"\bAUTO_INCREMENT\b", 5, "AUTO_INCREMENT"),
    (r"\bENGINE\s*=\s*(?:InnoDB|MyISAM|MEMORY|CSV)\b", 5, "ENGINE=..."),
    (r"\b(?:DEFAULT\s+)?(?:CHARACTER\s+SET|CHARSET)\s*=\s*\w+", 5, "DEFAULT CHARSET"),
    (r"\bON\s+DUPLICATE\s+KEY\s+UPDATE\b", 5, "ON DUPLICATE KEY UPDATE"),
    (r"\bDELIMITER\s+\S+", 5, "DELIMITER (procedimientos MySQL)"),
    (r"\bSHOW\s+(?:TABLES|DATABASES|COLUMNS|CREATE\s+TABLE)\b", 5, "SHOW ..."),
    (r"\bUNSIGNED\b", 5, "UNSIGNED"),
    (r"\b(?:TINYINT|MEDIUMINT|LONGTEXT|MEDIUMTEXT|ENUM\s*\()\b", 3, "tipos propios de MySQL"),
    (r"\b(?:IFNULL|GROUP_CONCAT|DATE_FORMAT|LAST_INSERT_ID)\s*\(", 3, "funciones MySQL"),
    (r"\bLIMIT\s+\d+\s*,\s*\d+\b", 3, "LIMIT offset, count"),
    (r"\bDATETIME(?:\s*\(\d+\))?\b", 1, "DATETIME"),
    (r"\bUSE\s+[`'\"]?[a-zA-Z_]\w*[`'\"]?\s*;", 1, "USE db;"),
]

PATRONES_POSTGRES: List[Tuple[str, int, str]] = [
    (r"\b(?:SMALLSERIAL|SERIAL|BIGSERIAL)\b", 5, "SERIAL / BIGSERIAL"),
    (r"::[a-zA-Z_][a-zA-Z0-9_\[\]]*", 5, "operador cast ::tipo"),
    (r"\bILIKE\b", 5, "ILIKE"),
    (r"\bON\s+CONFLICT\b", 5, "ON CONFLICT"),
    (r"\bCREATE\s+EXTENSION\b", 5, "CREATE EXTENSION"),
    (r"\$[a-zA-Z_]*\$.*?\$[a-zA-Z_]*\$", 5, "bloque dollar-quoted $$...$$"),
    (r"\bLANGUAGE\s+plpgsql\b", 5, "LANGUAGE plpgsql"),
    (r"\b(?:JSONB|BYTEA|TIMESTAMPTZ|UUID|INET|CIDR)\b", 5, "tipos nativos PostgreSQL"),
    (r"\bRETURNING\s+(?:\*|[a-zA-Z_]\w*)", 3, "RETURNING"),
    (r"\b(?:STRING_AGG|ARRAY_AGG|DATE_TRUNC|GENERATE_SERIES)\s*\(", 3, "funciones PostgreSQL"),
    (r"\b(?:VARCHAR\s*\(\d+\)|TEXT|INT(?:EGER)?)\s*\[\s*\]", 3, "arrays tipo[]"),
    (r"\bGENERATED\s+(?:ALWAYS|BY\s+DEFAULT)\s+AS\s+IDENTITY\b", 2, "GENERATED AS IDENTITY"),
]
