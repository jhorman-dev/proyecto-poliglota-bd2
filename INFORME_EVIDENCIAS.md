# Informe Técnico de Evidencias
## Proyecto Final de Persistencia Políglota con Agentes de IA

| Campo | Detalle |
| :--- | :--- |
| **Institución** | Politécnico Colombiano Jaime Isaza Cadavid |
| **Asignatura** | Bases de Datos II |
| **Docente** | Manolo Pájaro Borrás |
| **Estudiante** | Jhorman |
| **Repositorio GitHub** | https://github.com/jhorman-dev/proyecto-poliglota-bd2 |

---

## 1. Objetivo y Arquitectura de Persistencia Políglota

El objetivo de este proyecto es diseñar e implementar una aplicación de escritorio en Python (**Tkinter / ttk**) que orquesta un pipeline multi-agente impulsado por **Gemini (`google-genai`)** sobre **5 contenedores Docker** para recibir un script SQL (MySQL o PostgreSQL) con errores deliberados, validarlo y corregirlo contra el motor real, poblarlo con la cantidad exacta de registros solicitada y migrar automáticamente su esquema, datos y consultas hacia tres paradigmas NoSQL: **MongoDB (Documental)**, **Apache Cassandra (Columnar)** y **Neo4j (Grafos)**.

### 1.1 Arquitectura Modular y Seguridad
El proyecto sigue separación de responsabilidades por capas:
- `config.py`: Variables de entorno desde `.env`, credenciales Docker, lista de respaldo de modelos Gemini y patrones regex ponderados.
- `db_connections.py`: Capa de conexión para PostgreSQL, MySQL, MongoDB, Apache Cassandra (`docker exec -i cassandra_destino cqlsh`, evitando fallos de compilación de `cassandra-driver` en Windows) y Neo4j.
- `motor_agentes.py`: Pipeline multi-agente de las 6 fases con reintentos automáticos y respaldo ante picos de demanda (`503`/`429`).
- `app_gui.py`: Interfaz gráfica en Tkinter con hilos secundarios (`threading.Thread`), barra de progreso y visor de 5 pestañas.
- `.gitignore` y `.env.example`: Garantizan que `GEMINI_API_KEY`, `venv/`, `__pycache__/` y temporales nunca se expongan en el repositorio Git.

![Arquitectura modular del proyecto en VS Code](evidencias/02_arquitectura_vscode.jpg)

### 1.2 Infraestructura Docker (`docker-compose.yml`)

| Motor | Imagen | Contenedor | Puerto(s) | Credenciales / Destino |
| :--- | :--- | :--- | :--- | :--- |
| PostgreSQL | `postgres:16-alpine` | `pg_validador` | `5433:5432` | `admin` / `secret` / BD `sandbox` |
| MySQL | `mysql:8.0` | `mysql_validador` | `3307:3306` | `root` / `secret` / BD `sandbox` |
| MongoDB | `mongo:7` | `mongo_destino` | `27017:27017` | BD `migracion_poliglota` |
| Apache Cassandra | `cassandra:4.1` | `cassandra_destino` | `9042:9042` | Keyspace `migracion_poliglota` (`MAX_HEAP_SIZE=512M`) |
| Neo4j | `neo4j:5-community` | `neo4j_destino` | `7474`, `7687` | `neo4j` / `secret123` (Plugin `apoc`) |

---

## 2. Evidencias de la Interfaz Gráfica y las 6 Fases Multi-Agente

### 2.1 Verificación de Conectividad de los 5 Contenedores Docker
Comprobación en vivo desde el botón **Verificar Docker** confirmando **`5/5 motores disponibles`**:

![Verificación de los 5 contenedores Docker](evidencias/01_verificar_docker.jpg)

### 2.2 Ejecución en Vivo del Pipeline de 6 Fases (`prueba_postgres_errores.sql`)
Se cargó el script `ejemplos_sql/prueba_postgres_errores.sql` (4 tablas con PK/FK, procedimiento almacenado PL/pgSQL `$$...$$`, `CALL`, 2 `SELECT` con `JOIN` y **3 errores deliberados**) con volumen de **`5` registros por tabla**.
El pipeline detectó automáticamente el dialecto `POSTGRES` (`25 pts`), detectó los errores, los corrigió y validó realmente en Docker al **intento 1**, y completó las 6 fases sin errores (incluyendo cambio automático de modelo Gemini ante saturación temporal):

![Ejecución en vivo de las 6 fases del pipeline](evidencias/03_ejecucion_6_fases.jpg)

### 2.3 Pestaña 1 — Resumen de Auditoría (`information_schema`)
Resumen de auditoría mostrando dialecto `POSTGRES` (`MySQL = 0 pts | PostgreSQL = 25 pts`), patrones encontrados, corrección en 1 intento, orden topológico (`cursos -> estudiantes -> inscripciones -> evaluaciones`), las 4 tablas con sus PKs, 3 relaciones FK y el procedimiento `certificar_inscripcion`:

![Resumen de auditoría en pestaña 1](evidencias/04_resumen_auditoria.jpg)

### 2.4 Pestaña 2 — SQL Corregido, Resultados y Descarga del `.sql`
Resultados reales ejecutados en PostgreSQL y funcionalidad de descarga/guardado del script corregido (`prueba_postgres_errores_corregido.sql`):

![SQL corregido y descarga en pestaña 2](evidencias/05_sql_corregido_descarga.jpg)

### 2.5 Pestaña 3 — Migración Documental a MongoDB
- **Decisión de modelado:** Se embebieron las `evaluaciones` (relación 1:N fuerte) como arreglo de subdocumentos dentro de cada documento de `inscripciones`, manteniendo `estudiantes` y `cursos` referenciados por ID.
- **Resultado:** 3 colecciones creadas (`cursos: 5`, `estudiantes: 5`, `inscripciones: 5`) y 3 pipelines de agregación ejecutados correctamente.

![Migración documental y pipelines en MongoDB](evidencias/06_pestana_mongodb.jpg)

### 2.6 Pestaña 4 — Migración Columnar a Apache Cassandra
- **Decisión de modelado:** Tablas CQL desnormalizadas orientadas a consultas (*query-driven*, sin `JOIN` ni `FK`): `inscripciones_detalladas` y `evaluaciones_detalladas`, con *partition key* `bucket` y *clustering columns* ordenadas (`inscripcion_id ASC`, `nota DESC`).
- **Resultado:** Esquema, registros y 3 consultas CQL ejecutados directamente vía `docker exec -i cassandra_destino cqlsh`.

![Migración columnar y salidas cqlsh en Cassandra](evidencias/07_pestana_cassandra.jpg)

---

## 3. Verificación Directa en los 4 Motores Contenedorizados

### 3.1 Verificación en PostgreSQL (`pg_validador`)
Se confirma la existencia de las 4 tablas y exactamente **5 registros por tabla**:

![Verificación en PostgreSQL](evidencias/08_verificacion_postgres.png)

### 3.2 Verificación en MongoDB (`mongo_destino`)
Se confirman las 3 colecciones creadas en `migracion_poliglota` con **5 documentos** cada una:

![Verificación en MongoDB](evidencias/09_verificacion_mongodb.png)

### 3.3 Verificación en Apache Cassandra (`cassandra_destino`)
Se confirman las tablas CQL desnormalizadas `evaluaciones_detalladas` e `inscripciones_detalladas` dentro del keyspace `migracion_poliglota`:

![Verificación en Apache Cassandra](evidencias/10_verificacion_cassandra.png)

### 3.4 Verificación Visual del Grafo en Neo4j Browser (`http://localhost:7474`)
Se confirma la carga de **20 nodos** (`Curso: 5`, `Estudiante: 5`, `Evaluacion: 5`, `Inscripcion: 5`) y **15 relaciones dirigidas** (`INSCRITO_EN: 5`, `PARA_CURSO: 5`, `TIENE_EVALUACION: 5`) visualizadas en Neo4j Browser mediante `MATCH (n)-[r]->(m) RETURN n, r, m`:

![Grafo visual en Neo4j Browser](evidencias/11_grafo_neo4j_browser.png)

---

## 4. Resumen Comparativo de Decisiones de Modelado Políglota

| Paradigma | Motor | Estrategia Aplicada | Fortaleza Principal |
| :--- | :--- | :--- | :--- |
| **Relacional** | PostgreSQL 16 / MySQL 8 | Normalización (3FN), PK/FK estrictas y procedimientos almacenados | Consistencia ACID e integridad referencial |
| **Documental** | MongoDB 7 | Embebido de `evaluaciones` en `inscripciones` (1:N) y referencias a `estudiantes`/`cursos` | Lecturas rápidas de agregados completos sin múltiples `JOIN` |
| **Columnar** | Apache Cassandra 4.1 | Tablas CQL desnormalizadas (`inscripciones_detalladas`, `evaluaciones_detalladas`) orientadas a consulta | Alta escalabilidad horizontal y velocidad de lectura por clave |
| **Grafos** | Neo4j 5 Community | 20 nodos etiquetados y 15 relaciones dirigidas (`INSCRITO_EN`, `PARA_CURSO`, `TIENE_EVALUACION`) | Recorrido eficiente de relaciones complejas y análisis visual |

---

## 5. Conclusiones

1. La combinación de análisis determinista (patrones regex ponderados + `sqlglot` + validación real con `ROLLBACK`/BD temporal en Docker) con agentes de Gemini permitió detectar y reparar errores sintácticos y semánticos reales de forma autónoma antes de materializar el esquema.
2. Inspeccionar directamente `information_schema` y ordenar las tablas topológicamente garantizó la inserción exacta de los 5 registros por tabla solicitados sin violaciones de llaves foráneas.
3. Un mismo esquema relacional fue migrado y verificado de forma coherente sobre cuatro motores distintos (PostgreSQL, MongoDB, Apache Cassandra y Neo4j), aplicando las buenas prácticas de modelado propias de cada paradigma.
