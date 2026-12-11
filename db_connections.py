"""
Capa de conexión y persistencia para los 5 motores contenedorizados en Docker:
- PostgreSQL 16 (psycopg2)
- MySQL 8.0 (mysql-connector-python)
- MongoDB 7 (pymongo)
- Apache Cassandra 4.1 (vía subprocess + `docker exec -i cassandra_destino cqlsh`)
- Neo4j 5 Community (neo4j driver oficial)

Mantiene toda la comunicación con bases de datos desacoplada de la lógica de
agentes (`motor_agentes.py`) y de la interfaz gráfica (`app_gui.py`).
"""

from collections import deque
import json
import subprocess
from typing import Any, Dict, List, Optional, Tuple

import mysql.connector
import psycopg2
from neo4j import GraphDatabase
from pymongo import MongoClient

from config import (
    CASSANDRA_CONTAINER,
    CASSANDRA_KEYSPACE,
    Dialecto,
    MONGO_DB,
    MONGO_URI,
    NEO4J_AUTH,
    NEO4J_URI,
    SQL_CONFIG,
)


def _cotizar_identificador(nombre: str, dialecto: Dialecto) -> str:
    """Escapa de forma segura el nombre de una tabla o columna según el motor SQL."""
    if dialecto == "postgres":
        return '"' + nombre.replace('"', '""') + '"'
    return "`" + nombre.replace("`", "``") + "`"


def _serializar_json_seguro(objeto: Any) -> Any:
    """Convierte tipos no serializables (Decimal, datetime, ObjectId, etc.) a tipos JSON."""
    return json.loads(json.dumps(objeto, default=str))


# ==============================================================================
# CONEXIONES Y OPERACIONES SQL (POSTGRESQL Y MYSQL)
# ==============================================================================
def conectar_sql(dialecto: Dialecto, database_override: Optional[str] = None):
    """Abre una conexión al contenedor SQL correspondiente (PostgreSQL o MySQL)."""
    cfg = dict(SQL_CONFIG[dialecto])
    if database_override is not None:
        key = "dbname" if dialecto == "postgres" else "database"
        if database_override == "":
            cfg.pop(key, None)
        else:
            cfg[key] = database_override

    if dialecto == "postgres":
        cfg.setdefault("connect_timeout", 10)
        return psycopg2.connect(**cfg)

    cfg.setdefault("connection_timeout", 10)
    return mysql.connector.connect(**cfg)


def _drenar_resultados_mysql(cursor) -> List[List[Dict[str, Any]]]:
    """
    Consume cualquier conjunto de filas pendiente en un cursor de MySQL
    (incluyendo múltiples resultsets de procedimientos almacenados) para evitar
    errores 'Unread result found'.
    """
    conjuntos: List[List[Dict[str, Any]]] = []
    if getattr(cursor, "with_rows", False) and cursor.description:
        cols = [d[0] for d in cursor.description]
        filas = [dict(zip(cols, f)) for f in cursor.fetchall()]
        conjuntos.append(_serializar_json_seguro(filas))

    if hasattr(cursor, "stored_results"):
        for res in cursor.stored_results():
            if res.description:
                cols = [d[0] for d in res.description]
                filas = [dict(zip(cols, f)) for f in res.fetchall()]
                conjuntos.append(_serializar_json_seguro(filas))
    return conjuntos


def limpiar_sandbox_sql(dialecto: Dialecto) -> None:
    """Reinicia completamente la base de datos sandbox en el contenedor SQL."""
    if dialecto == "postgres":
        conn = conectar_sql("postgres")
        try:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("DROP SCHEMA IF EXISTS public CASCADE;")
                cur.execute("CREATE SCHEMA public;")
        finally:
            conn.close()
    else:
        db = str(SQL_CONFIG["mysql"]["database"])
        conn = conectar_sql("mysql", database_override="")
        try:
            conn.autocommit = True
            cur = conn.cursor()
            cur.execute(f"DROP DATABASE IF EXISTS {_cotizar_identificador(db, 'mysql')};")
            cur.execute(
                f"CREATE DATABASE {_cotizar_identificador(db, 'mysql')} "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
            )
            cur.close()
        finally:
            if conn.is_connected():
                conn.close()


def validar_sentencias_en_docker(
    sentencias: List[str],
    dialecto: Dialecto,
) -> Tuple[bool, Optional[str]]:
    """
    Valida la ejecución real de un conjunto de sentencias (DDL, DML,
    procedimientos almacenados y consultas) contra el motor Docker correspondiente:
    - PostgreSQL: ejecuta dentro de una transacción con ROLLBACK garantizado.
    - MySQL: crea y elimina la base de datos temporal `sandbox_check`.
    """
    if not sentencias:
        return False, "No se encontraron sentencias SQL para validar."

    if dialecto == "postgres":
        conn = None
        try:
            conn = conectar_sql("postgres")
            conn.autocommit = False
            with conn.cursor() as cur:
                cur.execute("DROP SCHEMA IF EXISTS public CASCADE;")
                cur.execute("CREATE SCHEMA public;")
                for stmt in sentencias:
                    cur.execute(stmt)
                    if cur.description:
                        cur.fetchall()
            conn.rollback()
            return True, None
        except Exception as exc:
            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass
            return False, f"[PostgreSQL Docker] {exc}"
        finally:
            if conn:
                conn.close()

    # Validación real en MySQL mediante BD temporal sandbox_check
    conn = None
    try:
        conn = conectar_sql("mysql", database_override="")
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute("DROP DATABASE IF EXISTS `sandbox_check`;")
        cur.execute(
            "CREATE DATABASE `sandbox_check` "
            "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
        )
        cur.execute("USE `sandbox_check`;")
        for stmt in sentencias:
            cur.execute(stmt)
            _drenar_resultados_mysql(cur)
        cur.close()
        return True, None
    except Exception as exc:
        return False, f"[MySQL Docker] {exc}"
    finally:
        if conn and conn.is_connected():
            try:
                cur_cleanup = conn.cursor()
                cur_cleanup.execute("DROP DATABASE IF EXISTS `sandbox_check`;")
                cur_cleanup.close()
            except Exception:
                pass
            conn.close()


def aplicar_ddl_en_sandbox(sentencias_ddl: List[str], dialecto: Dialecto) -> int:
    """
    Limpia el sandbox y aplica todas las sentencias DDL y procedimientos/funciones.
    Retorna el número de sentencias aplicadas.
    """
    limpiar_sandbox_sql(dialecto)
    conn = conectar_sql(dialecto)
    aplicadas = 0
    try:
        cur = conn.cursor()
        for stmt in sentencias_ddl:
            cur.execute(stmt)
            if dialecto == "mysql":
                _drenar_resultados_mysql(cur)
            aplicadas += 1
        conn.commit()
        cur.close()
        return aplicadas
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise RuntimeError(f"Error al materializar DDL/Procedimientos en {dialecto.upper()}: {exc}") from exc
    finally:
        conn.close()


def calcular_orden_topologico(
    tablas: List[str],
    relaciones: List[Dict[str, str]],
) -> List[str]:
    """
    Ordena las tablas de modo que toda tabla padre (referenciada) aparezca
    antes que sus tablas hijo (que tienen la FK). Maneja autorreferencias y
    posibles ciclos sin entrar en bucle infinito.
    """
    grafo: Dict[str, set] = {t: set() for t in tablas}
    grado_entrada: Dict[str, int] = {t: 0 for t in tablas}

    for rel in relaciones:
        hijo = rel["desde_tabla"]
        padre = rel["hacia_tabla"]
        if hijo in grafo and padre in grafo and hijo != padre:
            if hijo not in grafo[padre]:
                grafo[padre].add(hijo)
                grado_entrada[hijo] += 1

    cola = deque(sorted(t for t, deg in grado_entrada.items() if deg == 0))
    orden: List[str] = []

    while cola:
        actual = cola.popleft()
        orden.append(actual)
        for vecino in sorted(grafo[actual]):
            grado_entrada[vecino] -= 1
            if grado_entrada[vecino] == 0:
                cola.append(vecino)

    # Si existe algún ciclo mutuo, añade las tablas restantes al final en orden alfabético
    restantes = [t for t in sorted(tablas) if t not in orden]
    orden.extend(restantes)
    return orden


def inspeccionar_information_schema(dialecto: Dialecto) -> Dict[str, Any]:
    """
    Consulta directamente `information_schema` en el motor real de Docker para
    extraer tablas, columnas, tipos de datos, PKs, FKs, rutinas y orden topológico.
    """
    conn = conectar_sql(dialecto)
    esquema: Dict[str, Any] = {
        "dialecto": dialecto,
        "tablas": {},
        "relaciones": [],
        "procedimientos": [],
        "orden_topologico": [],
    }
    try:
        cur = conn.cursor()
        if dialecto == "postgres":
            cur.execute(
                """
                SELECT table_name, column_name, data_type, is_nullable, column_default
                FROM information_schema.columns
                WHERE table_schema = 'public'
                ORDER BY table_name, ordinal_position;
                """
            )
            for tabla, col, tipo, nulo, default in cur.fetchall():
                esquema["tablas"].setdefault(tabla, {"columnas": [], "pk": []})
                esquema["tablas"][tabla]["columnas"].append(
                    {
                        "nombre": col,
                        "tipo": tipo,
                        "nullable": nulo == "YES",
                        "default": default,
                    }
                )

            cur.execute(
                """
                SELECT DISTINCT tc.table_name, kcu.column_name, kcu.ordinal_position
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name
                 AND tc.table_schema = kcu.table_schema
                WHERE tc.constraint_type = 'PRIMARY KEY'
                  AND tc.table_schema = 'public'
                ORDER BY tc.table_name, kcu.ordinal_position;
                """
            )
            for tabla, col, _ in cur.fetchall():
                if tabla in esquema["tablas"] and col not in esquema["tablas"][tabla]["pk"]:
                    esquema["tablas"][tabla]["pk"].append(col)

            cur.execute(
                """
                SELECT DISTINCT
                    tc.table_name,
                    kcu.column_name,
                    ccu.table_name AS referenced_table,
                    ccu.column_name AS referenced_column
                FROM information_schema.table_constraints AS tc
                JOIN information_schema.key_column_usage AS kcu
                  ON tc.constraint_name = kcu.constraint_name
                 AND tc.table_schema = kcu.table_schema
                JOIN information_schema.constraint_column_usage AS ccu
                  ON ccu.constraint_name = tc.constraint_name
                 AND ccu.table_schema = tc.table_schema
                WHERE tc.constraint_type = 'FOREIGN KEY'
                  AND tc.table_schema = 'public'
                ORDER BY tc.table_name, kcu.column_name;
                """
            )
            for t_o, c_o, t_d, c_d in cur.fetchall():
                esquema["relaciones"].append(
                    {
                        "desde_tabla": t_o,
                        "desde_columna": c_o,
                        "hacia_tabla": t_d,
                        "hacia_columna": c_d,
                    }
                )

            cur.execute(
                """
                SELECT routine_name, routine_type
                FROM information_schema.routines
                WHERE specific_schema = 'public'
                ORDER BY routine_name;
                """
            )
            for nom, tipo in cur.fetchall():
                esquema["procedimientos"].append({"nombre": nom, "tipo": tipo})

        else:
            db = str(SQL_CONFIG["mysql"]["database"])
            cur.execute(
                """
                SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE, IS_NULLABLE, COLUMN_KEY, COLUMN_DEFAULT, EXTRA
                FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = %s
                ORDER BY TABLE_NAME, ORDINAL_POSITION;
                """,
                (db,),
            )
            for tabla, col, tipo, nulo, key, default, extra in cur.fetchall():
                esquema["tablas"].setdefault(tabla, {"columnas": [], "pk": []})
                esquema["tablas"][tabla]["columnas"].append(
                    {
                        "nombre": col,
                        "tipo": tipo,
                        "nullable": nulo == "YES",
                        "default": default,
                        "extra": extra or "",
                    }
                )
                if key == "PRI" and col not in esquema["tablas"][tabla]["pk"]:
                    esquema["tablas"][tabla]["pk"].append(col)

            cur.execute(
                """
                SELECT DISTINCT
                    TABLE_NAME,
                    COLUMN_NAME,
                    REFERENCED_TABLE_NAME,
                    REFERENCED_COLUMN_NAME
                FROM information_schema.KEY_COLUMN_USAGE
                WHERE TABLE_SCHEMA = %s
                  AND REFERENCED_TABLE_NAME IS NOT NULL
                ORDER BY TABLE_NAME, COLUMN_NAME;
                """,
                (db,),
            )
            for t_o, c_o, t_d, c_d in cur.fetchall():
                esquema["relaciones"].append(
                    {
                        "desde_tabla": t_o,
                        "desde_columna": c_o,
                        "hacia_tabla": t_d,
                        "hacia_columna": c_d,
                    }
                )

            cur.execute(
                """
                SELECT ROUTINE_NAME, ROUTINE_TYPE
                FROM information_schema.ROUTINES
                WHERE ROUTINE_SCHEMA = %s
                ORDER BY ROUTINE_NAME;
                """,
                (db,),
            )
            for nom, tipo in cur.fetchall():
                esquema["procedimientos"].append({"nombre": nom, "tipo": tipo})

        cur.close()
    finally:
        conn.close()

    esquema["orden_topologico"] = calcular_orden_topologico(
        list(esquema["tablas"].keys()),
        esquema["relaciones"],
    )
    return esquema


def vaciar_tablas_sql(orden_topologico: List[str], dialecto: Dialecto) -> None:
    """Limpia los registros existentes en las tablas antes de reintentar el poblado."""
    if not orden_topologico:
        return
    conn = conectar_sql(dialecto)
    try:
        cur = conn.cursor()
        if dialecto == "postgres":
            lista = ", ".join(_cotizar_identificador(t, "postgres") for t in orden_topologico)
            cur.execute(f"TRUNCATE TABLE {lista} RESTART IDENTITY CASCADE;")
        else:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0;")
            for tabla in reversed(orden_topologico):
                cur.execute(f"TRUNCATE TABLE {_cotizar_identificador(tabla, 'mysql')};")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1;")
        conn.commit()
        cur.close()
    finally:
        conn.close()


def sincronizar_secuencias_postgres(esquema: Dict[str, Any]) -> None:
    """
    Ajusta las secuencias SERIAL/IDENTITY en PostgreSQL tras inserciones con IDs
    explícitos, evitando colisiones si un procedimiento almacenado inserta luego.
    """
    conn = conectar_sql("postgres")
    try:
        with conn.cursor() as cur:
            for tabla, meta in esquema["tablas"].items():
                for col in meta.get("pk", []):
                    cur.execute(
                        "SELECT pg_get_serial_sequence(%s, %s);",
                        (f"public.{tabla}", col),
                    )
                    row = cur.fetchone()
                    if row and row[0]:
                        seq_name = row[0]
                        t_q = _cotizar_identificador(tabla, "postgres")
                        c_q = _cotizar_identificador(col, "postgres")
                        cur.execute(
                            f"SELECT setval(%s, COALESCE((SELECT MAX({c_q}) FROM {t_q}), 1), true);",
                            (seq_name,),
                        )
        conn.commit()
    except Exception:
        conn.rollback()
    finally:
        conn.close()


def ejecutar_inserts_sql(
    sentencias: List[str],
    dialecto: Dialecto,
    orden_topologico: List[str],
) -> None:
    """
    Vacía las tablas del sandbox y ejecuta atómicamente todas las sentencias
    INSERT generadas por el agente poblador.
    """
    if not sentencias:
        raise RuntimeError("El agente poblador no generó ninguna sentencia INSERT.")

    vaciar_tablas_sql(orden_topologico, dialecto)
    conn = conectar_sql(dialecto)
    try:
        conn.autocommit = False
        cur = conn.cursor()
        for stmt in sentencias:
            cur.execute(stmt)
        conn.commit()
        cur.close()
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        raise RuntimeError(str(exc)) from exc
    finally:
        conn.close()


def verificar_conteo_registros(tablas: List[str], dialecto: Dialecto) -> Dict[str, int]:
    """Retorna el conteo real de filas por cada tabla en el motor SQL."""
    conteos: Dict[str, int] = {}
    conn = conectar_sql(dialecto)
    try:
        cur = conn.cursor()
        for tabla in tablas:
            t_q = _cotizar_identificador(tabla, dialecto)
            cur.execute(f"SELECT COUNT(*) FROM {t_q};")
            conteos[tabla] = int(cur.fetchone()[0])
        cur.close()
    finally:
        conn.close()
    return conteos


def extraer_datos_sql(tablas: List[str], dialecto: Dialecto) -> Dict[str, List[Dict[str, Any]]]:
    """Extrae todos los registros reales insertados en cada tabla del motor SQL."""
    datos: Dict[str, List[Dict[str, Any]]] = {}
    conn = conectar_sql(dialecto)
    try:
        cur = conn.cursor()
        for tabla in tablas:
            t_q = _cotizar_identificador(tabla, dialecto)
            cur.execute(f"SELECT * FROM {t_q};")
            cols = [d[0] for d in cur.description]
            filas = [dict(zip(cols, fila)) for fila in cur.fetchall()]
            datos[tabla] = _serializar_json_seguro(filas)
        cur.close()
    finally:
        conn.close()
    return datos


def ejecutar_consultas_sql_motor(
    consultas: List[str],
    dialecto: Dialecto,
) -> List[Dict[str, Any]]:
    """
    Ejecuta consultas SELECT / WITH / CALL / SHOW en el motor SQL real
    capturando sus resultados (o error individual sin abortar el resto).
    """
    resultados: List[Dict[str, Any]] = []
    conn = conectar_sql(dialecto)
    try:
        cur = conn.cursor()
        for q in consultas:
            try:
                cur.execute(q)
                if dialecto == "mysql":
                    conjuntos = _drenar_resultados_mysql(cur)
                    conn.commit()
                    if conjuntos:
                        filas = conjuntos[0] if len(conjuntos) == 1 else [f for sub in conjuntos for f in sub]
                    else:
                        filas = [
                            {
                                "mensaje": (
                                    "Procedimiento/sentencia ejecutada correctamente "
                                    "(sin filas de retorno)."
                                )
                            }
                        ]
                else:
                    if cur.description:
                        cols = [d[0] for d in cur.description]
                        filas = _serializar_json_seguro([dict(zip(cols, f)) for f in cur.fetchall()])
                    else:
                        conn.commit()
                        filas = [
                            {
                                "mensaje": (
                                    "Procedimiento/sentencia ejecutada correctamente "
                                    "(sin filas de retorno)."
                                )
                            }
                        ]
                resultados.append({"consulta": q, "filas": filas})
            except Exception as exc:
                try:
                    conn.rollback()
                except Exception:
                    pass
                resultados.append({"consulta": q, "error": str(exc), "filas": []})
        cur.close()
    finally:
        conn.close()
    return resultados


# ==============================================================================
# MONGODB (DOCUMENTAL)
# ==============================================================================
def cargar_y_consultar_mongodb(
    colecciones: Dict[str, List[Dict[str, Any]]],
    consultas_equivalentes: List[Dict[str, Any]],
) -> Tuple[Dict[str, int], List[Dict[str, Any]]]:
    """
    Limpia la base de datos destino en MongoDB, inserta los documentos reales
    por colección y ejecuta los pipelines de agregación equivalentes.
    """
    mongo_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=8000)
    try:
        mongo_client.admin.command("ping")
        mongo_client.drop_database(MONGO_DB)
        db = mongo_client[MONGO_DB]

        resumen_cols: Dict[str, int] = {}
        for nombre_col, docs in colecciones.items():
            col = db[nombre_col]
            docs_copia = [dict(d) for d in docs] if docs else []
            if docs_copia:
                col.insert_many(docs_copia)
            resumen_cols[nombre_col] = len(docs_copia)

        resultados_consultas: List[Dict[str, Any]] = []
        for item in consultas_equivalentes:
            col_name = item.get("coleccion", "")
            pipeline = item.get("pipeline", [])
            sql_orig = item.get("sql_original", "")
            expr_mongo = f"db.{col_name}.aggregate({json.dumps(pipeline, ensure_ascii=False)})"
            try:
                docs_res = list(db[col_name].aggregate(pipeline))
                resultados_consultas.append(
                    {
                        "sql_original": sql_orig,
                        "consulta_mongo": expr_mongo,
                        "resultados": _serializar_json_seguro(docs_res),
                    }
                )
            except Exception as exc:
                resultados_consultas.append(
                    {
                        "sql_original": sql_orig,
                        "consulta_mongo": expr_mongo,
                        "error": str(exc),
                        "resultados": [],
                    }
                )

        return resumen_cols, resultados_consultas
    finally:
        mongo_client.close()


# ==============================================================================
# APACHE CASSANDRA (COLUMNAR VÍA DOCKER EXEC CQLSH - SIN CASSANDRA-DRIVER)
# ==============================================================================
def ejecutar_cql_docker(script_cql: str, timeout: int = 90) -> str:
    """
    Ejecuta comandos CQL directamente en el contenedor `cassandra_destino`
    mediante `docker exec -i cassandra_destino cqlsh`, evitando problemas de
    compilación de `cassandra-driver` en Windows.
    """
    try:
        res = subprocess.run(
            ["docker", "exec", "-i", CASSANDRA_CONTAINER, "cqlsh"],
            input=script_cql,
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "No se encontró el ejecutable `docker` en el PATH del sistema."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"Tiempo de espera agotado ({timeout}s) ejecutando cqlsh en '{CASSANDRA_CONTAINER}'."
        ) from exc

    if res.returncode != 0:
        detalle = (res.stderr or "").strip() or (res.stdout or "").strip()
        raise RuntimeError(detalle or f"cqlsh finalizó con código {res.returncode}.")
    return (res.stdout or "").strip()


def _normalizar_sentencia_cql(stmt: str) -> str:
    limpia = stmt.strip()
    if limpia and not limpia.endswith(";"):
        limpia += ";"
    return limpia


def cargar_y_consultar_cassandra(
    create_tables: List[str],
    inserts: List[str],
    consultas_cql: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Recrea el KEYSPACE en Cassandra, crea las tablas CQL, inserta los datos y
    ejecuta las consultas CQL equivalentes vía `docker exec ... cqlsh`.
    """
    ddl_norm = [_normalizar_sentencia_cql(s) for s in create_tables if s.strip()]
    ins_norm = [_normalizar_sentencia_cql(s) for s in inserts if s.strip()]

    script_carga = (
        f"DROP KEYSPACE IF EXISTS {CASSANDRA_KEYSPACE};\n"
        f"CREATE KEYSPACE {CASSANDRA_KEYSPACE} "
        f"WITH replication = {{'class': 'SimpleStrategy', 'replication_factor': 1}};\n"
        f"USE {CASSANDRA_KEYSPACE};\n"
        + "\n".join(ddl_norm)
        + "\n"
        + "\n".join(ins_norm)
        + "\n"
    )
    ejecutar_cql_docker(script_carga)

    resultados_cql: List[Dict[str, Any]] = []
    for item in consultas_cql:
        sql_orig = item.get("sql_original", "")
        cql_q = _normalizar_sentencia_cql(item.get("cql", ""))
        try:
            salida = ejecutar_cql_docker(f"USE {CASSANDRA_KEYSPACE};\n{cql_q}\n")
            resultados_cql.append(
                {
                    "sql_original": sql_orig,
                    "cql": cql_q,
                    "salida_cqlsh": salida,
                }
            )
        except Exception as exc:
            resultados_cql.append(
                {
                    "sql_original": sql_orig,
                    "cql": cql_q,
                    "error": str(exc),
                }
            )
    return resultados_cql


# ==============================================================================
# NEO4J (BASES DE DATOS DE GRAFOS)
# ==============================================================================
def cargar_y_consultar_neo4j(
    nodos: List[str],
    relaciones: List[str],
    consultas_cypher: List[Dict[str, Any]],
) -> Tuple[int, int, List[Dict[str, Any]]]:
    """
    Limpia el grafo en Neo4j (`MATCH (n) DETACH DELETE n`), carga nodos y
    relaciones en Cypher, verifica el conteo real en el grafo y ejecuta las
    consultas Cypher equivalentes.
    """
    driver = GraphDatabase.driver(NEO4J_URI, auth=NEO4J_AUTH)
    try:
        driver.verify_connectivity()
        with driver.session() as session:
            session.run("MATCH (n) DETACH DELETE n")

            for stmt in nodos:
                limpia = stmt.strip().rstrip(";")
                if limpia:
                    session.run(limpia)

            for stmt in relaciones:
                limpia = stmt.strip().rstrip(";")
                if limpia:
                    session.run(limpia)

            total_nodos = session.run("MATCH (n) RETURN count(n) AS total").single()["total"]
            total_rels = session.run("MATCH ()-[r]->() RETURN count(r) AS total").single()["total"]

            resultados_cypher: List[Dict[str, Any]] = []
            for item in consultas_cypher:
                sql_orig = item.get("sql_original", "")
                cypher_q = item.get("cypher", "").strip().rstrip(";")
                try:
                    records = [r.data() for r in session.run(cypher_q)]
                    resultados_cypher.append(
                        {
                            "sql_original": sql_orig,
                            "cypher": cypher_q,
                            "resultados": _serializar_json_seguro(records),
                        }
                    )
                except Exception as exc:
                    resultados_cypher.append(
                        {
                            "sql_original": sql_orig,
                            "cypher": cypher_q,
                            "error": str(exc),
                            "resultados": [],
                        }
                    )

        return int(total_nodos), int(total_rels), resultados_cypher
    finally:
        driver.close()


# ==============================================================================
# DIAGNÓSTICO DE CONTENEDORES DOCKER
# ==============================================================================
def verificar_estado_contenedores() -> Dict[str, Tuple[bool, str]]:
    """Comprueba la disponibilidad de los 5 motores Docker antes de ejecutar el pipeline."""
    estado: Dict[str, Tuple[bool, str]] = {}

    # 1. PostgreSQL
    try:
        conn = conectar_sql("postgres")
        conn.close()
        estado["PostgreSQL (5433)"] = (True, "Conectado")
    except Exception as exc:
        estado["PostgreSQL (5433)"] = (False, str(exc).splitlines()[0])

    # 2. MySQL
    try:
        conn = conectar_sql("mysql")
        conn.close()
        estado["MySQL (3307)"] = (True, "Conectado")
    except Exception as exc:
        estado["MySQL (3307)"] = (False, str(exc).splitlines()[0])

    # 3. MongoDB
    try:
        cli = MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000)
        cli.admin.command("ping")
        cli.close()
        estado["MongoDB (27017)"] = (True, "Conectado")
    except Exception as exc:
        estado["MongoDB (27017)"] = (False, str(exc).splitlines()[0])

    # 4. Cassandra
    try:
        ejecutar_cql_docker("DESCRIBE KEYSPACES;", timeout=15)
        estado["Cassandra (9042)"] = (True, "Conectado vía cqlsh")
    except Exception as exc:
        estado["Cassandra (9042)"] = (False, str(exc).splitlines()[0])

    # 5. Neo4j
    try:
        drv = GraphDatabase.driver(NEO4J_URI, auth=NEO4J_AUTH)
        drv.verify_connectivity()
        drv.close()
        estado["Neo4j (7687)"] = (True, "Conectado")
    except Exception as exc:
        estado["Neo4j (7687)"] = (False, str(exc).splitlines()[0])

    return estado
