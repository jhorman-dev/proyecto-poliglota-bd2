"""
Motor Multi-Agente del Orquestador Políglota (6 Fases Obligatorias).

Orquesta agentes basados en `gemini-2.5-flash` (`google-genai`) sobre los
contenedores Docker (PostgreSQL, MySQL, MongoDB, Apache Cassandra y Neo4j):
  Fase 1: Detección estricta de dialecto, validación estática + Docker y autocorrección.
  Fase 2: Materialización de DDL/Procedimientos e inspección real de `information_schema`.
  Fase 3: Poblado sintético exacto con integridad referencial + ejecución de consultas SQL.
  Fase 4: Migración documental a MongoDB + pipelines de agregación equivalentes.
  Fase 5: Migración columnar a Apache Cassandra vía `docker exec cqlsh` + consultas CQL.
  Fase 6: Migración de grafos a Neo4j en Cypher + consultas Cypher equivalentes.
"""

import json
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import sqlglot
from google import genai
from google.genai import types
from sqlglot.errors import ParseError

from config import (
    CASSANDRA_KEYSPACE,
    Dialecto,
    GEMINI_API_KEY,
    MAX_REGISTROS_TABLA,
    MAX_REINTENTOS_AGENTE,
    MIN_REGISTROS_TABLA,
    MODELO_GEMINI,
    MODELOS_GEMINI_FALLBACK,
    MONGO_DB,
    NEO4J_BROWSER_URL,
    PATRONES_MYSQL,
    PATRONES_POSTGRES,
)
from db_connections import (
    aplicar_ddl_en_sandbox,
    cargar_y_consultar_cassandra,
    cargar_y_consultar_mongodb,
    cargar_y_consultar_neo4j,
    ejecutar_consultas_sql_motor,
    ejecutar_inserts_sql,
    extraer_datos_sql,
    inspeccionar_information_schema,
    sincronizar_secuencias_postgres,
    validar_sentencias_en_docker,
    verificar_conteo_registros,
)

LogFn = Callable[[str], None]
FaseFn = Optional[Callable[[str], None]]


# ==============================================================================
# UTILIDADES DE GEMINI Y PROCESAMIENTO DE SQL
# ==============================================================================
def obtener_cliente_gemini() -> genai.Client:
    """Inicializa el cliente oficial `google.genai.Client` leyendo GEMINI_API_KEY desde `.env`."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip() or GEMINI_API_KEY
    if not api_key:
        raise RuntimeError(
            "Falta la variable GEMINI_API_KEY. Copia `.env.example` como `.env` "
            "y configura tu clave real de Google AI Studio."
        )
    return genai.Client(api_key=api_key)


def invocar_gemini(
    client: genai.Client,
    prompt: str,
    log: LogFn,
    json_mode: bool = False,
) -> str:
    """
    Invoca Gemini con tolerancia automática a picos de demanda (503/429/404):
    intenta el modelo principal y, ante errores transitorios del servidor,
    aplica espera breve y fallback a modelos equivalentes disponibles.
    """
    modelos_unicos: List[str] = []
    for m in MODELOS_GEMINI_FALLBACK:
        if m and m not in modelos_unicos:
            modelos_unicos.append(m)

    config_req = (
        types.GenerateContentConfig(response_mime_type="application/json")
        if json_mode
        else None
    )
    ultimo_error: Optional[Exception] = None

    for idx, modelo in enumerate(modelos_unicos):
        try:
            if config_req is not None:
                resp = client.models.generate_content(
                    model=modelo,
                    contents=prompt,
                    config=config_req,
                )
            else:
                resp = client.models.generate_content(
                    model=modelo,
                    contents=prompt,
                )
            return resp.text or ""
        except Exception as exc:
            ultimo_error = exc
            msg = str(exc)
            es_transitorio = any(
                cod in msg for cod in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "404", "NOT_FOUND")
            )
            if es_transitorio and idx < len(modelos_unicos) - 1:
                siguiente = modelos_unicos[idx + 1]
                log(f"  [Gemini] {modelo} temporalmente saturado/no disponible; cambiando a {siguiente}...")
                time.sleep(2)
                continue
            raise

    raise RuntimeError(f"Todos los modelos Gemini fallaron: {ultimo_error}")


def limpiar_bloques_codigo(texto: str) -> str:
    """Extrae únicamente el código si Gemini lo envuelve en bloques Markdown ```sql ... ```."""
    match = re.search(r"```(?:\w+)?\s*(.*?)```", texto, re.IGNORECASE | re.DOTALL)
    return match.group(1).strip() if match else texto.strip()


def parsear_json_agente(texto: Optional[str]) -> Dict[str, Any]:
    """Parsea la salida JSON de un agente limpiando posibles bloques Markdown accidentales."""
    crudo = limpiar_bloques_codigo(texto or "")
    if not crudo:
        raise ValueError("El agente devolvió una respuesta vacía cuando se esperaba JSON.")
    return json.loads(crudo)


def limpiar_sql_para_deteccion(sql: str) -> str:
    """
    Elimina comentarios (--, #, /* */) y literales de texto ('...') antes de
    evaluar patrones regex ponderados, evitando falsos positivos.
    Conserva bloques dollar-quoted ($$...$$) propios de PostgreSQL.
    """
    limpio = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    limpio = re.sub(r"(?:--|#)[^\n]*", " ", limpio)
    limpio = re.sub(r"'(?:''|\\.|[^'\\])*'", "''", limpio)
    return limpio


def _sin_comentarios_iniciales(stmt: str) -> str:
    """Elimina comentarios al inicio de una sentencia para clasificar correctamente su verbo SQL."""
    s = stmt.lstrip()
    while s:
        if s.startswith("--") or s.startswith("#"):
            salto = s.find("\n")
            s = "" if salto == -1 else s[salto + 1 :].lstrip()
        elif s.startswith("/*"):
            fin = s.find("*/", 2)
            s = "" if fin == -1 else s[fin + 2 :].lstrip()
        else:
            break
    return s


def dividir_sentencias_sql(sql: str, dialecto: Dialecto) -> List[str]:
    """
    Divide un script SQL en sentencias ejecutables respetando procedimientos almacenados:
    - MySQL: soporta directivas `DELIMITER // ... //` y `DELIMITER ;`.
    - PostgreSQL: soporta bloques dollar-quoted `$$ ... $$` y `$tag$ ... $tag$`.
    """
    if dialecto == "mysql":
        sentencias: List[str] = []
        delimitador = ";"
        buffer: List[str] = []

        for linea in sql.splitlines():
            m = re.match(r"^\s*DELIMITER\s+(\S+)\s*$", linea, re.IGNORECASE)
            if m:
                pendiente = "\n".join(buffer).strip()
                if pendiente:
                    if pendiente.endswith(delimitador):
                        pendiente = pendiente[: -len(delimitador)].strip()
                    if _sin_comentarios_iniciales(pendiente):
                        sentencias.append(pendiente)
                    buffer = []
                delimitador = m.group(1)
                continue

            # Ignora líneas que solo contienen comentarios cuando el buffer está vacío
            linea_strip = linea.strip()
            if not buffer and (not linea_strip or linea_strip.startswith("--") or linea_strip.startswith("#")):
                continue

            buffer.append(linea)
            acumulado = "\n".join(buffer).strip()
            if acumulado.endswith(delimitador):
                stmt = acumulado[: -len(delimitador)].strip()
                if _sin_comentarios_iniciales(stmt):
                    sentencias.append(stmt)
                buffer = []

        resto = "\n".join(buffer).strip()
        if resto.endswith(delimitador):
            resto = resto[: -len(delimitador)].strip()
        if _sin_comentarios_iniciales(resto):
            sentencias.append(resto)
        return sentencias

    # PostgreSQL: escaneo carácter a carácter respetando comillas, comentarios y $tag$...$tag$
    sentencias = []
    actual: List[str] = []
    i, n = 0, len(sql)
    en_comilla_simple = False
    tag_dolar: Optional[str] = None

    while i < n:
        ch = sql[i]

        if not en_comilla_simple and not tag_dolar and sql[i : i + 2] == "--":
            fin = sql.find("\n", i)
            i = n if fin == -1 else fin + 1
            continue

        if not en_comilla_simple and not tag_dolar and sql[i : i + 2] == "/*":
            fin = sql.find("*/", i + 2)
            i = n if fin == -1 else fin + 2
            continue

        if not tag_dolar and ch == "'":
            if en_comilla_simple and i + 1 < n and sql[i + 1] == "'":
                actual.append("''")
                i += 2
                continue
            en_comilla_simple = not en_comilla_simple
            actual.append(ch)
            i += 1
            continue

        if not en_comilla_simple and ch == "$":
            m = re.match(r"\$[a-zA-Z_][a-zA-Z0-9_]*\$|\$\$", sql[i:])
            if m:
                etiqueta = m.group(0)
                if tag_dolar is None:
                    tag_dolar = etiqueta
                elif tag_dolar == etiqueta:
                    tag_dolar = None
                actual.append(etiqueta)
                i += len(etiqueta)
                continue

        if not en_comilla_simple and not tag_dolar and ch == ";":
            stmt = "".join(actual).strip()
            if _sin_comentarios_iniciales(stmt):
                sentencias.append(stmt)
            actual = []
            i += 1
            continue

        actual.append(ch)
        i += 1

    resto = "".join(actual).strip()
    if _sin_comentarios_iniciales(resto):
        sentencias.append(resto)
    return sentencias


def es_procedimiento_o_funcion(stmt: str) -> bool:
    limpio = _sin_comentarios_iniciales(stmt)
    return bool(
        re.match(
            r"^CREATE\s+(?:OR\s+REPLACE\s+)?(?:DEFINER\s*=\s*\S+\s+)?"
            r"(?:PROCEDURE|FUNCTION|TRIGGER)\b",
            limpio,
            re.IGNORECASE,
        )
    )


def es_consulta_o_llamada(stmt: str) -> bool:
    limpio = _sin_comentarios_iniciales(stmt)
    return bool(re.match(r"^(?:SELECT|WITH|CALL|SHOW)\b", limpio, re.IGNORECASE))


def es_dml_modificacion(stmt: str) -> bool:
    limpio = _sin_comentarios_iniciales(stmt)
    return bool(re.match(r"^(?:INSERT|UPDATE|DELETE)\b", limpio, re.IGNORECASE))


def es_comando_bd_global(stmt: str) -> bool:
    limpio = _sin_comentarios_iniciales(stmt)
    return bool(
        re.match(
            r"^(?:USE\b|CREATE\s+DATABASE\b|DROP\s+DATABASE\b|CREATE\s+SCHEMA\b|DROP\s+SCHEMA\b)",
            limpio,
            re.IGNORECASE,
        )
    )


# ==============================================================================
# FASE 1: DETECCIÓN ESTRICTA, VALIDACIÓN EN DOCKER Y AUTOCORRECCIÓN SQL
# ==============================================================================
def validar_sintaxis_estatica(sql: str, dialecto: Dialecto) -> Tuple[bool, Optional[str]]:
    """
    Valida sintaxis estática con `sqlglot`, omitiendo bloques de procedimientos,
    funciones o triggers que se validan directamente contra el motor Docker.
    """
    sentencias = dividir_sentencias_sql(sql, dialecto)
    if not sentencias:
        return False, "El script está vacío o no contiene sentencias SQL reconocibles."

    for stmt in sentencias:
        if es_procedimiento_o_funcion(stmt):
            continue
        try:
            parseadas = sqlglot.parse(stmt, read=dialecto)
            if not parseadas or all(p is None for p in parseadas):
                return False, f"[Sintaxis sqlglot] No se pudo parsear la sentencia: {stmt[:80]}"
        except ParseError as exc:
            err_limpio = re.sub(r"\x1b\[[0-9;]*m", "", str(exc))
            return False, f"[Sintaxis sqlglot] {err_limpio}"

    return True, None


def detectar_dialecto(sql: str) -> Tuple[Dialecto, Dict[str, Any]]:
    """
    Distingue estrictamente MySQL vs. PostgreSQL limpiando comentarios y
    literales de texto antes de evaluar patrones regex ponderados + sqlglot.
    """
    limpio = limpiar_sql_para_deteccion(sql)
    p_mysql, p_pg = 0, 0
    h_mysql: List[str] = []
    h_pg: List[str] = []

    for patron, peso, etiqueta in PATRONES_MYSQL:
        if re.search(patron, limpio, re.IGNORECASE | re.DOTALL):
            p_mysql += peso
            h_mysql.append(f"{etiqueta} (+{peso})")

    for patron, peso, etiqueta in PATRONES_POSTGRES:
        if re.search(patron, limpio, re.IGNORECASE | re.DOTALL):
            p_pg += peso
            h_pg.append(f"{etiqueta} (+{peso})")

    val_my, _ = validar_sintaxis_estatica(sql, "mysql")
    val_pg, _ = validar_sintaxis_estatica(sql, "postgres")

    if val_my and not val_pg:
        p_mysql += 4
        h_mysql.append("parseo exclusivo sqlglot (+4)")
    elif val_pg and not val_my:
        p_pg += 4
        h_pg.append("parseo exclusivo sqlglot (+4)")

    dialecto: Dialecto = "postgres" if p_pg > p_mysql else "mysql"
    detalles = {
        "dialecto": dialecto,
        "puntos_mysql": p_mysql,
        "puntos_postgres": p_pg,
        "hallazgos_mysql": h_mysql,
        "hallazgos_postgres": h_pg,
        "valido_sqlglot_mysql": val_my,
        "valido_sqlglot_postgres": val_pg,
    }
    return dialecto, detalles


def validar_en_docker(sql: str, dialecto: Dialecto) -> Tuple[bool, Optional[str]]:
    """Divide el script y valida su ejecución real contra el contenedor Docker correspondiente."""
    sentencias = [
        s for s in dividir_sentencias_sql(sql, dialecto) if not es_comando_bd_global(s)
    ]
    return validar_sentencias_en_docker(sentencias, dialecto)


def agente_revisar_y_corregir(
    client: genai.Client,
    sql_original: str,
    dialecto: Dialecto,
    log: LogFn,
    max_reintentos: int = MAX_REINTENTOS_AGENTE,
) -> Tuple[str, Dict[str, Any]]:
    """
    Fase 1: Valida sintaxis estática (`sqlglot`) y ejecución real en Docker
    (ROLLBACK en PostgreSQL / BD temporal `sandbox_check` en MySQL). Si hay
    errores, inicia un ciclo iterativo de hasta 3 reintentos con Gemini.
    """
    ok_sin, err_sin = validar_sintaxis_estatica(sql_original, dialecto)
    if ok_sin:
        ok_doc, err_doc = validar_en_docker(sql_original, dialecto)
    else:
        ok_doc, err_doc = False, err_sin

    if ok_sin and ok_doc:
        log(f"[Fase 1] Script válido en sintaxis (sqlglot) y en {dialecto.upper()} Docker sin necesidad de corrección.")
        return sql_original.strip(), {
            "requirio_correccion": False,
            "intentos": 0,
            "error_inicial": None,
        }

    error_inicial = err_doc or err_sin or "Error de validación desconocido."
    log(f"[Fase 1] Error detectado: {error_inicial}")
    log(f"[Fase 1] Invocando al Agente Corrector SQL ({MODELO_GEMINI})...")

    sql_actual = sql_original
    ultimo_error = error_inicial

    for intento in range(1, max_reintentos + 1):
        prompt = f"""Eres un DBA Senior experto en {dialecto.upper()}.
Corrige el siguiente script SQL (tablas, restricciones PK/FK, tipos de datos, procedimientos almacenados y consultas SELECT/CALL) para que sea 100% válido y ejecutable en {dialecto.upper()}.

REGLAS ESTRICTAS:
1. Mantén intacta la intención original del negocio, las tablas, las relaciones PK/FK, los procedimientos y las consultas.
2. No uses sentencias CREATE DATABASE ni USE; asume que la base de datos sandbox ya está seleccionada.
3. Si el dialecto es MySQL y hay procedimientos almacenados, envuelve cada procedimiento con `DELIMITER //` antes de `CREATE PROCEDURE` y `DELIMITER ;` al final.
4. Si el dialecto es PostgreSQL y hay procedimientos o funciones, usa bloques `$$ ... $$` y `LANGUAGE plpgsql`.
5. Devuelve ÚNICAMENTE el código SQL corregido, sin explicaciones ni texto adicional.

Error detectado:
{ultimo_error}

Script SQL a corregir:
```sql
{sql_actual}
```"""

        texto_resp = invocar_gemini(client, prompt, log, json_mode=False)
        candidato = limpiar_bloques_codigo(texto_resp)

        ok_sin, err_sin = validar_sintaxis_estatica(candidato, dialecto)
        if not ok_sin:
            sql_actual = candidato
            ultimo_error = err_sin or "Error de sintaxis en sqlglot."
            log(f"  [Reintento {intento}/{max_reintentos}] Falló validación estática: {ultimo_error}")
            continue

        ok_doc, err_doc = validar_en_docker(candidato, dialecto)
        if ok_doc:
            log(f"[Fase 1] Script corregido y validado realmente en {dialecto.upper()} Docker (intento {intento}).")
            return candidato, {
                "requirio_correccion": True,
                "intentos": intento,
                "error_inicial": error_inicial,
            }

        sql_actual = candidato
        ultimo_error = err_doc or "Error de ejecución en Docker."
        log(f"  [Reintento {intento}/{max_reintentos}] Falló validación real en Docker: {ultimo_error}")

    raise RuntimeError(
        f"El Agente Corrector no logró validar el script tras {max_reintentos} intentos. "
        f"Último error: {ultimo_error}"
    )


# ==============================================================================
# FASE 2: MATERIALIZACIÓN E INSPECCIÓN DE RELACIONES
# ==============================================================================
def materializar_ddl_y_rutinas(
    sql_corregido: str,
    dialecto: Dialecto,
    log: LogFn,
) -> List[str]:
    """
    Aplica DDL y procedimientos almacenados corregidos sobre el sandbox limpio
    en Docker, separando las consultas `SELECT`/`CALL` para ejecutarlas después
    del poblado sintético.
    """
    sentencias = dividir_sentencias_sql(sql_corregido, dialecto)
    sentencias_ddl: List[str] = []
    consultas_usuario: List[str] = []
    dml_omitido = 0

    for stmt in sentencias:
        if es_comando_bd_global(stmt):
            continue
        if es_consulta_o_llamada(stmt):
            consultas_usuario.append(stmt)
        elif es_dml_modificacion(stmt):
            # Se difiere al Agente Poblador para respetar exactamente el N solicitado en la GUI
            dml_omitido += 1
        else:
            sentencias_ddl.append(stmt)

    aplicadas = aplicar_ddl_en_sandbox(sentencias_ddl, dialecto)
    log(f"[Fase 2] Materializadas {aplicadas} sentencias DDL/Procedimientos en {dialecto.upper()} sandbox.")
    if dml_omitido:
        log(f"[Fase 2] {dml_omitido} sentencia(s) DML del script se reemplazan por el poblado sintético exacto.")
    log(f"[Fase 2] Consultas SELECT/CALL separadas para ejecutar tras poblar: {len(consultas_usuario)}")
    return consultas_usuario


def inspeccionar_esquema(dialecto: Dialecto, log: LogFn) -> Dict[str, Any]:
    """Consulta `information_schema` en el motor real y reporta estructura y orden topológico."""
    esquema = inspeccionar_information_schema(dialecto)
    log(
        f"[Fase 2] Inspección information_schema: {len(esquema['tablas'])} tablas | "
        f"{len(esquema['relaciones'])} FKs | {len(esquema['procedimientos'])} rutinas/procedimientos."
    )
    log(f"[Fase 2] Orden topológico de inserción: {' -> '.join(esquema['orden_topologico']) or 'N/A'}")
    return esquema


# ==============================================================================
# FASE 3: POBLADO SINTÉTICO CON INTEGRIDAD REFERENCIAL Y CONSULTAS SQL
# ==============================================================================
def agente_poblar_sql(
    client: genai.Client,
    esquema: Dict[str, Any],
    dialecto: Dialecto,
    registros_por_tabla: int,
    log: LogFn,
    max_reintentos: int = MAX_REINTENTOS_AGENTE,
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Fase 3: Genera e inserta exactamente `registros_por_tabla` registros por
    tabla respetando orden topológico y todas las restricciones (PK, FK, NOT NULL,
    UNIQUE, CHECK), con ciclo automático de reintentos.
    """
    orden = esquema["orden_topologico"]
    if not orden:
        raise RuntimeError("No se encontraron tablas en `information_schema` para poblar.")

    ultimo_error = ""
    for intento in range(1, max_reintentos + 1):
        prompt = f"""Eres un Ingeniero de Datos experto en {dialecto.upper()}.
Genera sentencias INSERT válidas para poblar TODAS las tablas del esquema con EXACTAMENTE {registros_por_tabla} registros realistas y coherentes en CADA tabla.

REGLAS OBLIGATORIAS:
1. Respeta estrictamente este orden topológico (tablas padre antes que tablas hijo):
   {json.dumps(orden, ensure_ascii=False)}
2. Inserta EXACTAMENTE {registros_por_tabla} filas en CADA tabla listada. Ni una más, ni una menos.
3. Usa IDs enteros explícitos secuenciales del 1 al {registros_por_tabla} en columnas PK enteras (SERIAL / AUTO_INCREMENT / INT PRIMARY KEY) para garantizar integridad referencial con todas las llaves foráneas.
4. En tablas hijo con FOREIGN KEY hacia una tabla padre, todos los valores FK deben existir entre los IDs 1..{registros_por_tabla} del padre.
5. Respeta restricciones NOT NULL, UNIQUE (genera correos, códigos y nombres únicos por fila), CHECK (montos positivos, fechas válidas, estados permitidos) y tipos de datos exactos.
6. En tablas puente con PK compuesta (ej. pedido_id, producto_id), garantiza combinaciones únicas por fila.
7. Devuelve ÚNICAMENTE sentencias `INSERT INTO ...;` válidas para {dialecto.upper()}, sin comentarios innecesarios ni explicaciones.

Esquema extraído desde information_schema:
{json.dumps(esquema, indent=2, ensure_ascii=False)}

{f'ERROR DEL INTENTO ANTERIOR (corrígelo completamente): {ultimo_error}' if ultimo_error else ''}
"""
        texto_resp = invocar_gemini(client, prompt, log, json_mode=False)
        sql_inserts = limpiar_bloques_codigo(texto_resp)
        sentencias = dividir_sentencias_sql(sql_inserts, dialecto)

        try:
            ejecutar_inserts_sql(sentencias, dialecto, orden)
            conteos = verificar_conteo_registros(orden, dialecto)
            faltantes = {
                t: c for t, c in conteos.items() if c != registros_por_tabla
            }
            if faltantes:
                raise RuntimeError(
                    f"Conteo exacto incumplido (se pidieron {registros_por_tabla} por tabla): "
                    f"{json.dumps(faltantes, ensure_ascii=False)}"
                )

            if dialecto == "postgres":
                sincronizar_secuencias_postgres(esquema)

            log(
                f"[Fase 3] Poblado exacto verificado: {registros_por_tabla} registros/tabla "
                f"en {len(orden)} tablas ({dialecto.upper()}, intento {intento})."
            )
            return extraer_datos_sql(orden, dialecto)

        except Exception as exc:
            ultimo_error = str(exc)
            log(f"  [Poblador Reintento {intento}/{max_reintentos}] Error: {ultimo_error}")
            if intento == max_reintentos:
                raise RuntimeError(
                    f"No se pudo poblar {dialecto.upper()} tras {max_reintentos} intentos: {ultimo_error}"
                ) from exc

    return {}


def ejecutar_consultas_sql(
    consultas: List[str],
    esquema: Dict[str, Any],
    dialecto: Dialecto,
    log: LogFn,
) -> List[Dict[str, Any]]:
    """
    Ejecuta las consultas `SELECT`/`CALL` del script original tras poblar.
    Si el script no incluía consultas, ejecuta `SELECT * FROM <tabla> LIMIT 5`.
    """
    consultas_efectivas = list(consultas)
    if not consultas_efectivas:
        consultas_efectivas = [
            f"SELECT * FROM {tabla} LIMIT 5" for tabla in esquema["orden_topologico"]
        ]
        log("[Fase 3] El script no incluía SELECT/CALL; se generaron consultas `SELECT * LIMIT 5` por tabla.")

    resultados = ejecutar_consultas_sql_motor(consultas_efectivas, dialecto)
    log(f"[Fase 3] Ejecutadas {len(resultados)} consultas/procedimientos en {dialecto.upper()}.")
    return resultados


# ==============================================================================
# FASE 4: MIGRACIÓN DOCUMENTAL A MONGODB
# ==============================================================================
def agente_migrar_y_consultar_mongodb(
    client: genai.Client,
    esquema: Dict[str, Any],
    datos_sql: Dict[str, List[Dict[str, Any]]],
    consultas_sql: List[str],
    log: LogFn,
    max_reintentos: int = MAX_REINTENTOS_AGENTE,
) -> Dict[str, Any]:
    """
    Fase 4: Decide entidades a embeber (1:N fuertes) vs. referenciar (N:M o
    independientes), crea colecciones e inserta documentos reales en MongoDB, y
    traduce + ejecuta consultas SQL a pipelines de agregación equivalentes.
    """
    ultimo_error = ""
    for intento in range(1, max_reintentos + 1):
        prompt = f"""Eres un Arquitecto Senior de Bases de Datos Documentales experto en MongoDB.

TAREAS:
1. Analiza el esquema relacional y sus llaves foráneas para decidir qué entidades EMBEBER como subdocumentos/arreglos (relaciones 1:N fuertes o composición) y cuáles REFERENCIAR por ID (relaciones N:M o entidades maestras independientes).
2. Redacta una justificación técnica clara explicando cada decisión de modelado.
3. Construye las colecciones con TODOS los datos reales suministrados (sin omitir registros y conservando tipos numéricos cuando aplique).
4. Traduce cada consulta SQL listada a su pipeline de agregación equivalente en MongoDB válido para `collection.aggregate(pipeline)`. Si alguna sentencia original era un `CALL procedimiento(...)`, tradúcela a un pipeline que muestre los documentos afectados o el estado equivalente en MongoDB.

Devuelve ÚNICAMENTE un JSON válido con esta estructura exacta:
{{
  "justificacion_modelado": "Explicación técnica detallada de qué se embebió, qué se referenció y por qué",
  "colecciones": {{
    "nombre_coleccion": [
      {{ "_id": 1, "campo": "valor" }}
    ]
  }},
  "consultas_equivalentes": [
    {{
      "sql_original": "SELECT ...",
      "coleccion": "nombre_coleccion",
      "pipeline": [
        {{ "$match": {{}} }},
        {{ "$limit": 10 }}
      ]
    }}
  ]
}}

Esquema SQL:
{json.dumps(esquema, indent=2, ensure_ascii=False)}

Datos reales extraídos del motor SQL:
{json.dumps(datos_sql, indent=2, ensure_ascii=False)}

Consultas SQL a traducir:
{json.dumps(consultas_sql, indent=2, ensure_ascii=False)}

{f'ERROR DEL INTENTO ANTERIOR (corrígelo): {ultimo_error}' if ultimo_error else ''}
"""
        try:
            texto_resp = invocar_gemini(client, prompt, log, json_mode=True)
            plan = parsear_json_agente(texto_resp)
            colecciones = plan.get("colecciones")
            if not isinstance(colecciones, dict) or not colecciones:
                raise RuntimeError("El plan de MongoDB no contiene colecciones válidas.")

            resumen_cols, resultados_consultas = cargar_y_consultar_mongodb(
                colecciones,
                plan.get("consultas_equivalentes", []),
            )
            log(
                f"[Fase 4 - MongoDB] Base `{MONGO_DB}`: creadas {len(resumen_cols)} colecciones "
                f"y ejecutados {len(resultados_consultas)} pipelines equivalentes (intento {intento})."
            )
            return {
                "base_datos": MONGO_DB,
                "justificacion": plan.get("justificacion_modelado", ""),
                "colecciones": resumen_cols,
                "consultas": resultados_consultas,
            }
        except Exception as exc:
            ultimo_error = str(exc)
            log(f"  [MongoDB Reintento {intento}/{max_reintentos}] Error: {ultimo_error}")
            if intento == max_reintentos:
                raise RuntimeError(
                    f"Error al migrar a MongoDB tras {max_reintentos} intentos: {ultimo_error}"
                ) from exc

    return {}


# ==============================================================================
# FASE 5: MIGRACIÓN COLUMNAR A APACHE CASSANDRA (VÍA DOCKER CQLSH)
# ==============================================================================
def agente_migrar_y_consultar_cassandra(
    client: genai.Client,
    esquema: Dict[str, Any],
    datos_sql: Dict[str, List[Dict[str, Any]]],
    consultas_sql: List[str],
    log: LogFn,
    max_reintentos: int = MAX_REINTENTOS_AGENTE,
) -> Dict[str, Any]:
    """
    Fase 5: Diseña tablas CQL desnormalizadas orientadas a consultas (sin JOIN
    ni FK), valida/carga esquema y registros vía `docker exec -i cassandra_destino cqlsh`,
    y ejecuta consultas CQL equivalentes.
    """
    ultimo_error = ""
    for intento in range(1, max_reintentos + 1):
        prompt = f"""Eres un Arquitecto Senior experto en Apache Cassandra 4.1 (CQL 3).

TAREAS:
1. Diseña tablas CQL 3 desnormalizadas orientadas a consultas (query-driven, SIN JOINs ni FOREIGN KEYs).
2. Define claves de partición (partition keys) y columnas de agrupamiento (clustering columns) válidas y justifica técnicamente su elección.
3. Usa ÚNICAMENTE tipos CQL válidos: `int`, `bigint`, `text`, `decimal`, `double`, `boolean`, `timestamp`, `date`, `uuid`.
4. Genera sentencias `CREATE TABLE IF NOT EXISTS ...;` y `INSERT INTO ... VALUES (...);` con TODOS los datos reales desnormalizados.
5. Traduce cada consulta SQL listada a una sentencia `SELECT ...;` válida en CQL 3 sobre tus tablas (usa `ALLOW FILTERING` solo si es estrictamente necesario; nunca uses JOIN, GROUP BY complejo ni subconsultas no soportadas por Cassandra).

REGLAS CQL ESTRICTAS:
- Usa identificadores en minúsculas y snake_case sin palabras reservadas de CQL (`order`, `user`, `key`, `token`, `type`, `index`, `table`).
- Los textos van entre comillas simples `'...'` (escapando apóstrofes internos como `''`).
- Para columnas `timestamp` usa formato `'YYYY-MM-DD HH:MM:SS'` o usa tipo `text` si los valores de fecha tienen formatos variados.
- No incluyas `CREATE KEYSPACE` ni `USE` dentro de `create_tables` (el sistema ya crea y selecciona el keyspace `{CASSANDRA_KEYSPACE}`).
- Termina cada sentencia CQL con punto y coma `;`.

Devuelve ÚNICAMENTE un JSON válido con esta estructura exacta:
{{
  "justificacion_modelado": "Explicación técnica de partition keys, clustering columns y desnormalización",
  "create_tables": [
    "CREATE TABLE IF NOT EXISTS nombre_tabla (... PRIMARY KEY ((...), ...));"
  ],
  "inserts": [
    "INSERT INTO nombre_tabla (...) VALUES (...);"
  ],
  "consultas_cql": [
    {{
      "sql_original": "SELECT ...",
      "cql": "SELECT * FROM nombre_tabla LIMIT 10;"
    }}
  ]
}}

Esquema SQL:
{json.dumps(esquema, indent=2, ensure_ascii=False)}

Datos reales extraídos del motor SQL:
{json.dumps(datos_sql, indent=2, ensure_ascii=False)}

Consultas SQL a traducir:
{json.dumps(consultas_sql, indent=2, ensure_ascii=False)}

{f'ERROR CQL DEL INTENTO ANTERIOR (corrígelo completamente): {ultimo_error}' if ultimo_error else ''}
"""
        try:
            texto_resp = invocar_gemini(client, prompt, log, json_mode=True)
            plan = parsear_json_agente(texto_resp)
            create_tables = plan.get("create_tables", [])
            inserts = plan.get("inserts", [])
            if not create_tables:
                raise RuntimeError("El plan de Cassandra no incluye sentencias CREATE TABLE.")

            resultados_cql = cargar_y_consultar_cassandra(
                create_tables,
                inserts,
                plan.get("consultas_cql", []),
            )
            log(
                f"[Fase 5 - Cassandra] Keyspace `{CASSANDRA_KEYSPACE}`: creadas {len(create_tables)} tablas, "
                f"{len(inserts)} inserts y {len(resultados_cql)} consultas CQL (intento {intento})."
            )
            return {
                "keyspace": CASSANDRA_KEYSPACE,
                "justificacion": plan.get("justificacion_modelado", ""),
                "tablas": create_tables,
                "total_inserts": len(inserts),
                "consultas": resultados_cql,
            }
        except Exception as exc:
            ultimo_error = str(exc)
            log(f"  [Cassandra Reintento {intento}/{max_reintentos}] Error CQL: {ultimo_error}")
            if intento == max_reintentos:
                raise RuntimeError(
                    f"Error al migrar a Cassandra tras {max_reintentos} intentos: {ultimo_error}"
                ) from exc

    return {}


# ==============================================================================
# FASE 6: MIGRACIÓN DE GRAFOS A NEO4J
# ==============================================================================
def agente_migrar_y_consultar_neo4j(
    client: genai.Client,
    esquema: Dict[str, Any],
    datos_sql: Dict[str, List[Dict[str, Any]]],
    consultas_sql: List[str],
    log: LogFn,
    max_reintentos: int = MAX_REINTENTOS_AGENTE,
) -> Dict[str, Any]:
    """
    Fase 6: Transforma entidades en nodos `(:Etiqueta)` y FKs / tablas puente
    en relaciones dirigidas `[:TIPO_RELACION]`, limpia y carga Neo4j, y ejecuta
    consultas Cypher equivalentes.
    """
    ultimo_error = ""
    for intento in range(1, max_reintentos + 1):
        prompt = f"""Eres un Arquitecto Senior de Bases de Datos de Grafos experto en Neo4j 5 (Cypher).

TAREAS:
1. Transforma las entidades del esquema SQL en nodos con etiquetas claras en PascalCase (ej. `:Cliente`, `:Pedido`, `:Producto`) con todas sus propiedades relevantes.
2. Transforma las llaves foráneas y tablas puente (N:M) en relaciones dirigidas semánticas en MAYUSCULAS_CON_GUION (ej. `[:REALIZO]`, `[:CONTIENE {{cantidad: 2, subtotal: 50.0}}]`).
3. Traduce cada consulta SQL listada a una consulta Cypher (`MATCH ... RETURN ...`) que devuelva resultados equivalentes en formato tabular claro (evita devolver nodos crudos si puedes retornar propiedades legibles como `c.nombre AS cliente, p.total AS total`).

REGLAS CYPHER ESTRICTAS:
- Cada elemento de `nodos` y `relaciones` debe ser UNA sola sentencia Cypher válida SIN punto y coma al final.
- Usa `CREATE` para los nodos y `MATCH (a:EtiquetaA {{id: ...}}), (b:EtiquetaB {{id: ...}}) CREATE (a)-[:RELACION]->(b)` para las relaciones, asegurando que los nombres y tipos de las propiedades de búsqueda coincidan exactamente con los creados en `nodos`.
- Escapa correctamente las comillas simples en strings.
- Devuelve ÚNICAMENTE un JSON válido con esta estructura exacta:
{{
  "justificacion_modelado": "Explicación técnica de nodos, etiquetas, propiedades y relaciones dirigidas",
  "nodos": [
    "CREATE (:Cliente {{id: 1, nombre: 'Ana'}})"
  ],
  "relaciones": [
    "MATCH (a:Cliente {{id: 1}}), (b:Pedido {{id: 1}}) CREATE (a)-[:REALIZO]->(b)"
  ],
  "consultas_cypher": [
    {{
      "sql_original": "SELECT ...",
      "cypher": "MATCH (c:Cliente)-[:REALIZO]->(p:Pedido) RETURN c.nombre AS cliente, p.total AS total LIMIT 10"
    }}
  ]
}}

Esquema SQL:
{json.dumps(esquema, indent=2, ensure_ascii=False)}

Datos reales extraídos del motor SQL:
{json.dumps(datos_sql, indent=2, ensure_ascii=False)}

Consultas SQL a traducir:
{json.dumps(consultas_sql, indent=2, ensure_ascii=False)}

{f'ERROR CYPHER DEL INTENTO ANTERIOR (corrígelo completamente): {ultimo_error}' if ultimo_error else ''}
"""
        try:
            texto_resp = invocar_gemini(client, prompt, log, json_mode=True)
            plan = parsear_json_agente(texto_resp)
            nodos_stmts = plan.get("nodos", [])
            rels_stmts = plan.get("relaciones", [])
            if not nodos_stmts:
                raise RuntimeError("El plan de Neo4j no contiene sentencias para crear nodos.")

            total_nodos, total_rels, resultados_cypher = cargar_y_consultar_neo4j(
                nodos_stmts,
                rels_stmts,
                plan.get("consultas_cypher", []),
            )
            log(
                f"[Fase 6 - Neo4j] Grafo cargado: {total_nodos} nodos, {total_rels} relaciones "
                f"y {len(resultados_cypher)} consultas Cypher (intento {intento})."
            )
            return {
                "browser_url": NEO4J_BROWSER_URL,
                "justificacion": plan.get("justificacion_modelado", ""),
                "nodos": total_nodos,
                "relaciones": total_rels,
                "consultas": resultados_cypher,
            }
        except Exception as exc:
            ultimo_error = str(exc)
            log(f"  [Neo4j Reintento {intento}/{max_reintentos}] Error Cypher: {ultimo_error}")
            if intento == max_reintentos:
                raise RuntimeError(
                    f"Error al migrar a Neo4j tras {max_reintentos} intentos: {ultimo_error}"
                ) from exc

    return {}


# ==============================================================================
# ORQUESTADOR COMPLETO DE LAS 6 FASES
# ==============================================================================
def ejecutar_pipeline_completo(
    sql_original: str,
    registros_por_tabla: int,
    log: LogFn,
    fase_cb: FaseFn = None,
) -> Dict[str, Any]:
    """
    Ejecuta secuencialmente las 6 fases del pipeline multi-agente políglota.
    Invocado desde un hilo secundario en `app_gui.py`.
    """
    def _notificar_fase(texto: str) -> None:
        if fase_cb:
            fase_cb(texto)

    if not (MIN_REGISTROS_TABLA <= registros_por_tabla <= MAX_REGISTROS_TABLA):
        raise ValueError(
            f"El número de registros por tabla debe estar entre "
            f"{MIN_REGISTROS_TABLA} y {MAX_REGISTROS_TABLA}."
        )

    client = obtener_cliente_gemini()
    log("======================================================================")
    log("  INICIANDO PIPELINE MULTI-AGENTE DE PERSISTENCIA POLÍGLOTA (6 FASES)")
    log("======================================================================")

    # --- FASE 1: Detección estricta y autocorrección SQL ---
    _notificar_fase("Fase 1/6: Agente Detector y Corrector SQL...")
    dialecto, detalles = detectar_dialecto(sql_original)
    log(
        f"[Fase 1] Dialecto detectado: {dialecto.upper()} "
        f"(MySQL={detalles['puntos_mysql']} pts | PostgreSQL={detalles['puntos_postgres']} pts)"
    )
    sql_corregido, info_correccion = agente_revisar_y_corregir(
        client, sql_original, dialecto, log
    )

    # --- FASE 2: Materialización e inspección real ---
    _notificar_fase(f"Fase 2/6: Materializando DDL e inspeccionando {dialecto.upper()}...")
    consultas_usuario = materializar_ddl_y_rutinas(sql_corregido, dialecto, log)
    esquema = inspeccionar_esquema(dialecto, log)

    # --- FASE 3: Poblado sintético exacto + consultas SQL ---
    _notificar_fase(f"Fase 3/6: Agente Poblador ({registros_por_tabla} reg/tabla)...")
    datos_sql = agente_poblar_sql(client, esquema, dialecto, registros_por_tabla, log)
    resultados_sql = ejecutar_consultas_sql(consultas_usuario, esquema, dialecto, log)
    lista_consultas_efectivas = [r["consulta"] for r in resultados_sql]

    # --- FASE 4: Migración documental a MongoDB ---
    _notificar_fase("Fase 4/6: Agente Arquitecto MongoDB (Documental)...")
    res_mongo = agente_migrar_y_consultar_mongodb(
        client, esquema, datos_sql, lista_consultas_efectivas, log
    )

    # --- FASE 5: Migración columnar a Apache Cassandra ---
    _notificar_fase("Fase 5/6: Agente Arquitecto Cassandra (Columnar)...")
    res_cassandra = agente_migrar_y_consultar_cassandra(
        client, esquema, datos_sql, lista_consultas_efectivas, log
    )

    # --- FASE 6: Migración de grafos a Neo4j ---
    _notificar_fase("Fase 6/6: Agente Arquitecto Neo4j (Grafos)...")
    res_neo4j = agente_migrar_y_consultar_neo4j(
        client, esquema, datos_sql, lista_consultas_efectivas, log
    )

    _notificar_fase("Pipeline políglota completado con éxito")
    log("\n======================================================================")
    log("  PIPELINE POLÍGLOTA COMPLETADO CON ÉXITO EN TODOS LOS MOTORES")
    log("======================================================================")

    return {
        "detalles_dialecto": detalles,
        "info_correccion": info_correccion,
        "sql_original": sql_original,
        "sql_corregido": sql_corregido,
        "esquema": esquema,
        "datos_sql": datos_sql,
        "resultados_sql": resultados_sql,
        "mongodb": res_mongo,
        "cassandra": res_cassandra,
        "neo4j": res_neo4j,
    }
