# Orquestador Políglota Multi-Agente (Bases de Datos II)

Aplicación de escritorio en Python (**Tkinter / ttk**) que orquesta un pipeline multi-agente impulsado por **Gemini (`gemini-2.5-flash` vía `google-genai`)** sobre **5 contenedores Docker** para analizar, validar, corregir, poblar y migrar scripts SQL (**MySQL** o **PostgreSQL**) hacia tres paradigmas NoSQL:

- **Documental:** MongoDB 7
- **Columnar:** Apache Cassandra 4.1 (ejecución directa vía `docker exec -i cassandra_destino cqlsh`, sin compilar `cassandra-driver` en Windows)
- **Grafos:** Neo4j 5 Community (con plugin APOC y Neo4j Browser)

---

## 1. Arquitectura Modular del Proyecto

```text
proyecto_poliglota/
├── docker-compose.yml               # 5 motores contenedorizados y reproducibles
├── .env.example                     # Plantilla de variables de entorno (sin claves reales)
├── .gitignore                       # Excluye venv/, __pycache__/, .env, temporales y *.log
├── requirements.txt                 # Dependencias exactas de Python
├── README.md                        # Esta guía paso a paso
├── config.py                        # Variables de entorno, credenciales Docker y patrones regex ponderados
├── db_connections.py                # Capa de conexión y ejecución para Postgres, MySQL, Mongo, Cassandra y Neo4j
├── motor_agentes.py                 # Pipeline multi-agente de las 6 fases obligatorias
├── app_gui.py                       # Interfaz gráfica en Tkinter (hilos secundarios + 5 pestañas de auditoría)
└── ejemplos_sql/                    # Batería de scripts con PK/FK, procedimientos y errores deliberados
    ├── prueba_mysql_errores.sql
    └── prueba_postgres_errores.sql
```

### Las 6 Fases del Pipeline Multi-Agente
1. **Detección estricta y autocorrección SQL:** Limpia comentarios (`--`, `#`, `/* */`) y literales `'...'`, evalúa patrones ponderados por motor + `sqlglot`, y valida la ejecución real en Docker (`ROLLBACK` en PostgreSQL / BD temporal `sandbox_check` en MySQL) con hasta 3 reintentos de corrección con Gemini.
2. **Materialización e inspección de relaciones:** Aplica el DDL y los procedimientos almacenados (`DELIMITER` en MySQL / `$$...$$` en PostgreSQL) sobre el sandbox limpio e inspecciona `information_schema` (tablas, columnas, PK, FK, rutinas y orden topológico).
3. **Poblado sintético con integridad referencial:** Genera e inserta exactamente la cantidad de registros por tabla indicada en el `Spinbox` (1–50), respetando orden topológico y restricciones (`NOT NULL`, `UNIQUE`, `CHECK`, `FOREIGN KEY`), y ejecuta las consultas `SELECT`/`CALL`.
4. **Migración documental a MongoDB:** Decide qué entidades embeber (1:N fuertes) vs. referenciar (N:M o independientes), inserta documentos reales y ejecuta pipelines de agregación equivalentes.
5. **Migración columnar a Apache Cassandra:** Diseña tablas CQL desnormalizadas orientadas a consultas, carga el esquema/datos mediante `docker exec -i cassandra_destino cqlsh` y ejecuta consultas CQL equivalentes.
6. **Migración de grafos a Neo4j:** Limpia el grafo (`MATCH (n) DETACH DELETE n`), transforma entidades en nodos `(:Etiqueta)` y FKs/tablas puente en relaciones dirigidas `[:TIPO_RELACION]`, y ejecuta consultas Cypher equivalentes.

---

## 2. Requisitos Previos

- **Docker Desktop** instalado y en ejecución.
- **Python 3.10 o superior** (incluye `tkinter` por defecto en Windows).
- Una clave válida de **Google AI Studio (`GEMINI_API_KEY`)**.

---

## 3. Levantamiento de Infraestructura Docker

Abre una terminal dentro de la carpeta `proyecto_poliglota/` y ejecuta:

```powershell
docker compose up -d
```

Verifica que los 5 contenedores estén en ejecución:

```powershell
docker compose ps
```

> **Importante sobre Apache Cassandra:** Cassandra tarda aproximadamente **45 a 60 segundos** en terminar de iniciar tras el primer `docker compose up -d`. Puedes comprobar si ya está lista con:

```powershell
docker exec -i cassandra_destino cqlsh -e "DESCRIBE KEYSPACES;"
```

Cuando devuelva la lista de keyspaces del sistema (`system`, `system_auth`, etc.), Cassandra está lista para recibir migraciones.

### Tabla de Servicios y Credenciales Docker

| Servicio | Contenedor | Puerto(s) | Credenciales / Destino |
| :--- | :--- | :--- | :--- |
| PostgreSQL 16 | `pg_validador` | `5433` | Usuario: `admin` / Pass: `secret` / BD: `sandbox` |
| MySQL 8.0 | `mysql_validador` | `3307` | Usuario: `root` / Pass: `secret` / BD: `sandbox` |
| MongoDB 7 | `mongo_destino` | `27017` | URI: `mongodb://127.0.0.1:27017/` / BD: `migracion_poliglota` |
| Apache Cassandra 4.1 | `cassandra_destino` | `9042` | Acceso vía `docker exec -i cassandra_destino cqlsh` / Keyspace: `migracion_poliglota` |
| Neo4j 5 Community | `neo4j_destino` | `7474`, `7687` | Usuario: `neo4j` / Pass: `secret123` / Browser: `http://localhost:7474` |

---

## 4. Entorno Virtual y Dependencias Python

### En Windows (PowerShell)

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### En Linux / macOS

```bash
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

---

## 5. Configuración Segura de `.env`

1. Copia la plantilla `.env.example` como `.env`:

```powershell
Copy-Item .env.example .env
```

*(En Linux/macOS: `cp .env.example .env`)*

2. Edita `.env` y asigna tu clave real de Gemini:

```env
GEMINI_API_KEY=tu_clave_real_de_google_ai_studio
```

> **Seguridad:** El archivo `.env` está incluido en `.gitignore` y nunca debe subirse a Git.

---

## 6. Ejecución de la Aplicación de Escritorio

Con el entorno virtual activado y los 5 contenedores Docker arriba:

```powershell
python app_gui.py
```

### Flujo de uso recomendado en la demostración
1. Haz clic en **Verificar Docker** para confirmar que los 5 motores están disponibles (`5/5 motores activos`).
2. Haz clic en **Cargar archivo .sql** y selecciona `ejemplos_sql/prueba_mysql_errores.sql` o `ejemplos_sql/prueba_postgres_errores.sql` (o usa **Cargar Demo**).
3. Ajusta el **Spinbox** de *Registros por tabla* (entre `1` y `50`, por ejemplo `5`).
4. Haz clic en **Ejecutar Pipeline Políglota (6 Fases)** y observa el progreso en vivo sin congelamiento.
5. Revisa las 5 pestañas de resultados:
   - **1. Consola y Auditoría:** Dialecto detectado, puntajes, patrones, PKs, FKs y procedimientos.
   - **2. SQL Corregido y Resultados:** Script reparado (con botón **Guardar / Descargar SQL Corregido**) y resultados SQL.
   - **3. MongoDB:** Justificación embebido vs. referencia, colecciones y resultados de agregación.
   - **4. Apache Cassandra:** Justificación de partition keys, DDL CQL y salidas de `cqlsh`.
   - **5. Neo4j:** Justificación del grafo, conteo real de nodos/relaciones, resultados Cypher y enlace directo a `http://localhost:7474`.

---

## 7. Verificación Manual en Cada Motor (Para Evidencias / Sustentación)

- **PostgreSQL:**
  ```powershell
  docker exec -it pg_validador psql -U admin -d sandbox -c "\dt"
  ```
- **MySQL:**
  ```powershell
  docker exec -it mysql_validador mysql -uroot -psecret sandbox -e "SHOW TABLES;"
  ```
- **MongoDB:**
  ```powershell
  docker exec -it mongo_destino mongosh --eval "use migracion_poliglota; show collections;"
  ```
- **Apache Cassandra:**
  ```powershell
  docker exec -it cassandra_destino cqlsh -e "USE migracion_poliglota; DESCRIBE TABLES;"
  ```
- **Neo4j Browser:**
  Abre [http://localhost:7474](http://localhost:7474), inicia sesión con `neo4j` / `secret123` y ejecuta:
  ```cypher
  MATCH (n)-[r]->(m) RETURN n, r, m
  ```

---

## 8. Detener los Contenedores

Al finalizar las pruebas:

```powershell
docker compose down
```
