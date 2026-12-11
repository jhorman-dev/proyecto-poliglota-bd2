# Informe Técnico de Evidencias
## Proyecto Final de Persistencia Políglota con Agentes de IA

| Campo | Detalle |
| :--- | :--- |
| **Institución** | Politécnico Colombiano Jaime Isaza Cadavid |
| **Asignatura** | Bases de Datos II |
| **Docente** | Manolo Pájaro Borrás |
| **Estudiante** | Jhorman |
| **Repositorio GitHub** | https://github.com/jhorman-dev/proyecto-poliglota-bd2 |
| **Video Demostrativo** | *(Pegar aquí el enlace de tu video de 3 a 5 minutos)* |

---

## 1. Objetivo y Arquitectura de Persistencia Políglota

El objetivo de este proyecto es diseñar e implementar una aplicación de escritorio en Python (**Tkinter / ttk**) que orquesta un pipeline multi-agente impulsado por **Gemini (`google-genai`)** sobre **5 contenedores Docker** para recibir un script SQL (MySQL o PostgreSQL) con errores deliberados, validarlo y corregirlo contra el motor real, poblarlo con la cantidad exacta de registros solicitada y migrar automáticamente su esquema, datos y consultas hacia tres paradigmas NoSQL: **MongoDB (Documental)**, **Apache Cassandra (Columnar)** y **Neo4j (Grafos)**.

### 1.1 Flujo General del Sistema

```mermaid
flowchart LR
    SQL["Script SQL (.sql)\nMySQL o PostgreSQL"] --> F1["Fase 1\nDetección + sqlglot\n+ Validación Docker\n+ Agente Corrector"]
    F1 --> F2["Fase 2\nMaterialización DDL\n+ information_schema"]
    F2 --> F3["Fase 3\nPoblado Sintético Exacto\n+ Consultas SQL"]
    F3 --> F4["Fase 4\nMongoDB 7\n(Documental)"]
    F3 --> F5["Fase 5\nCassandra 4.1\n(Columnar via cqlsh)"]
    F3 --> F6["Fase 6\nNeo4j 5\n(Grafos en Cypher)"]
```

### 1.2 Arquitectura Modular y Seguridad
El código se estructuró siguiendo separación de responsabilidades:
- `config.py`: Variables de entorno desde `.env`, credenciales Docker, lista de respaldo de modelos Gemini y patrones regex ponderados.
- `db_connections.py`: Capa de acceso a datos para PostgreSQL, MySQL, MongoDB, Cassandra (`docker exec -i cassandra_destino cqlsh`, evitando fallos de compilación de `cassandra-driver` en Windows) y Neo4j.
- `motor_agentes.py`: Lógica de las 6 fases multi-agente con ciclos de reintentos automáticos y respaldo ante picos de demanda (`503`/`429`).
- `app_gui.py`: Interfaz gráfica responsiva en Tkinter con ejecución en hilo secundario (`threading.Thread`) y visor de 5 pestañas.
- `.gitignore` y `.env.example`: Garantizan que `GEMINI_API_KEY`, `venv/`, `__pycache__/` y temporales nunca se expongan en el repositorio Git.

### 1.3 Infraestructura Docker (`docker-compose.yml`)

| Motor | Imagen | Contenedor | Puerto(s) | Credenciales / Destino |
| :--- | :--- | :--- | :--- | :--- |
| PostgreSQL | `postgres:16-alpine` | `pg_validador` | `5433:5432` | `admin` / `secret` / BD `sandbox` |
| MySQL | `mysql:8.0` | `mysql_validador` | `3307:3306` | `root` / `secret` / BD `sandbox` |
| MongoDB | `mongo:7` | `mongo_destino` | `27017:27017` | BD `migracion_poliglota` |
| Apache Cassandra | `cassandra:4.1` | `cassandra_destino` | `9042:9042` | Keyspace `migracion_poliglota` (`MAX_HEAP_SIZE=512M`) |
| Neo4j | `neo4j:5-community` | `neo4j_destino` | `7474`, `7687` | `neo4j` / `secret123` (Plugin `apoc`) |

---

## 2. Caso de Prueba Ejecutado

Se utilizó el script `ejemplos_sql/prueba_postgres_errores.sql` (dominio: *Plataforma Académica Online*), que contiene:
- **4 tablas relacionadas con PK y FK:** `estudiantes`, `cursos`, `inscripciones` y `evaluaciones`.
- **1 procedimiento almacenado en PL/pgSQL:** `certificar_inscripcion(p_inscripcion_id INT)` con bloque `$$ ... $$`.
- **3 consultas/llamadas:** `CALL certificar_inscripcion(1)` y 2 `SELECT` con `JOIN`.
- **3 errores deliberados** para demostrar la autocorrección autónoma:
  1. Error de sintaxis en `inscripciones` (falta coma antes de `estado`).
  2. Error semántico en `evaluaciones` (FK apuntando a tabla inexistente `inscripcion` en singular).
  3. Error semántico en `certificar_inscripcion` (actualización de columna inexistente `estatus` en lugar de `estado`).
- **Volumen seleccionado en la interfaz:** `5` registros por tabla.

---

## 3. Evidencias de la Interfaz Gráfica y las 6 Fases

> **Instrucción:** Guarda tus capturas dentro de la carpeta `evidencias/` con los nombres indicados abajo (o pégalas directamente si pasas este documento a Word / Google Docs para exportar a PDF).

### 3.1 Verificación de los 5 Contenedores Docker (`5/5 motores activos`)
Comprobación desde el botón **Verificar Docker** en la aplicación de escritorio:

![Verificación de los 5 contenedores Docker](evidencias/01_verificar_docker.png)

### 3.2 Carga del Script con Errores Deliberados y Control de Volumen
Carga de `prueba_postgres_errores.sql` mostrando los 3 errores intencionales en el editor y el `Spinbox` configurado en `5` registros por tabla:

![Carga del script SQL con errores y Spinbox](evidencias/02_carga_script_errores.png)

### 3.3 Pestaña 1 — Consola en Tiempo Real y Resumen de Auditoría
Resultados verificados en ejecución:
- **Dialecto detectado:** `POSTGRES` (`MySQL = 0 pts | PostgreSQL = 25 pts`).
- **Autocorrección:** Reparado y validado en PostgreSQL Docker (con `ROLLBACK`) en el **intento 1**.
- **Inspección real de `information_schema`:** 4 tablas, 3 llaves foráneas, 1 procedimiento almacenado y orden topológico `cursos -> estudiantes -> inscripciones -> evaluaciones`.
- **Poblado sintético:** Exactamente `5` registros por tabla verificados con `SELECT COUNT(*)`.

![Pestaña 1 Consola y Auditoría](evidencias/03_pestana_consola_auditoria.png)

### 3.4 Pestaña 2 — Script SQL Corregido y Resultados en PostgreSQL
Muestra el script ya reparado, el botón **Guardar / Descargar SQL Corregido** y las salidas de las 3 consultas (`CALL` + 2 `SELECT` con `JOIN`):

![Pestaña 2 SQL Corregido y Resultados](evidencias/04_pestana_sql_corregido.png)

### 3.5 Pestaña 3 — Migración Documental a MongoDB
- **Decisión de modelado:** Se embebieron las evaluaciones (relación 1:N fuerte) dentro de los documentos de `inscripciones` y se mantuvieron `estudiantes` y `cursos` como colecciones referenciadas (relación N:M e independencia de entidades).
- **Resultado:** 3 colecciones creadas en `migracion_poliglota` (`cursos: 5`, `estudiantes: 5`, `inscripciones: 5`) y 3 pipelines de agregación ejecutados sin errores.

![Pestaña 3 MongoDB](evidencias/05_pestana_mongodb.png)

### 3.6 Pestaña 4 — Migración Columnar a Apache Cassandra
- **Decisión de modelado:** Diseño orientado a consultas (*query-driven*, sin `JOIN` ni `FK`), con tablas CQL desnormalizadas y *partition keys* / *clustering columns* acordes a los patrones de lectura.
- **Resultado:** Keyspace `migracion_poliglota`, 4 tablas CQL creadas, 20 inserts aplicados y 3 consultas CQL ejecutadas vía `docker exec -i cassandra_destino cqlsh`.

![Pestaña 4 Apache Cassandra](evidencias/06_pestana_cassandra.png)

### 3.7 Pestaña 5 — Migración de Grafos a Neo4j
- **Decisión de modelado:** Entidades transformadas en nodos (`:Estudiante`, `:Curso`, `:Inscripcion`, `:Evaluacion`) y llaves foráneas convertidas en relaciones dirigidas con semántica clara.
- **Resultado:** 20 nodos, 15 relaciones y 3 consultas Cypher ejecutadas sin errores.

![Pestaña 5 Neo4j](evidencias/07_pestana_neo4j.png)

---

## 4. Verificación Directa en los 4 Motores Contenedorizados

### 4.1 Verificación en PostgreSQL (`pg_validador` / DBeaver o `psql`)
Comando ejecutado:
```powershell
docker exec pg_validador psql -U admin -d sandbox -c "\dt" -c "SELECT 'cursos' AS tabla, count(*) FROM cursos UNION ALL SELECT 'estudiantes', count(*) FROM estudiantes UNION ALL SELECT 'inscripciones', count(*) FROM inscripciones UNION ALL SELECT 'evaluaciones', count(*) FROM evaluaciones ORDER BY tabla;"
```
Salida real obtenida del contenedor:
```text
           List of relations
 Schema |     Name      | Type  | Owner
--------+---------------+-------+-------
 public | cursos        | table | admin
 public | estudiantes   | table | admin
 public | evaluaciones  | table | admin
 public | inscripciones | table | admin
(4 rows)

     tabla     | count
---------------+-------
 cursos        |     5
 estudiantes   |     5
 evaluaciones  |     5
 inscripciones |     5
(4 rows)
```
![Verificación en PostgreSQL](evidencias/08_verificacion_postgres.png)

### 4.2 Verificación en MongoDB (`mongo_destino` / Compass o `mongosh`)
Comando ejecutado:
```powershell
docker exec mongo_destino mongosh --quiet --eval "db = db.getSiblingDB('migracion_poliglota'); db.getCollectionNames().forEach(c => print(c + ': ' + db[c].countDocuments() + ' documentos'));"
```
Salida real obtenida del contenedor:
```text
inscripciones: 5 documentos
cursos: 5 documentos
estudiantes: 5 documentos
```
![Verificación en MongoDB](evidencias/09_verificacion_mongodb.png)

### 4.3 Verificación en Apache Cassandra (`cassandra_destino` / `cqlsh`)
Comando ejecutado:
```powershell
docker exec cassandra_destino cqlsh -e "USE migracion_poliglota; DESCRIBE TABLES;"
```
Salida real obtenida del contenedor:
```text
estudiantes_por_curso  evaluaciones_por_estudiante
```
![Verificación en Cassandra](evidencias/10_verificacion_cassandra.png)

### 4.4 Verificación Visual del Grafo en Neo4j Browser (`http://localhost:7474`)
Verificación de conteo real mediante `cypher-shell`:
```text
etiqueta, total
["Curso"], 5
["Estudiante"], 5
["Inscripcion"], 5
["Evaluacion"], 5

relacion, total
"PERTENECE_A", 5
"REALIZO", 5
"PARA_CURSO", 5
```
Consulta Cypher ejecutada en Neo4j Browser para visualización del grafo:
```cypher
MATCH (n)-[r]->(m) RETURN n, r, m
```
![Grafo visual en Neo4j Browser](evidencias/11_grafo_neo4j_browser.png)

---

## 5. Resumen Comparativo de Decisiones de Modelado Políglota

| Paradigma | Motor | Estrategia Aplicada | Fortaleza Principal |
| :--- | :--- | :--- | :--- |
| **Relacional** | PostgreSQL 16 / MySQL 8 | Normalización (3FN), PK/FK estrictas y procedimientos almacenados | Consistencia ACID e integridad referencial |
| **Documental** | MongoDB 7 | Embebido en relaciones 1:N fuertes y referencias en N:M | Lecturas rápidas de agregados completos sin múltiples `JOIN` |
| **Columnar** | Apache Cassandra 4.1 | Tablas CQL desnormalizadas orientadas a consultas + *partition keys* | Alta escalabilidad horizontal y velocidad de escritura/lectura por clave |
| **Grafos** | Neo4j 5 Community | Nodos con etiquetas y relaciones dirigidas en Cypher | Recorrido eficiente de relaciones complejas y visualización de conexiones |

---

## 6. Conclusiones

1. La combinación de análisis determinista (patrones regex ponderados + `sqlglot` + validación real con `ROLLBACK`/BD temporal en Docker) con agentes generativos en Gemini permite corregir errores sintácticos y semánticos reales de forma autónoma antes de materializar el esquema.
2. Consultar `information_schema` y ordenar las tablas topológicamente garantiza un poblado sintético exacto sin violaciones de llaves foráneas.
3. Un mismo dominio de negocio puede convivir de manera coherente en cuatro paradigmas distintos (relacional, documental, columnar y grafos), adaptando el modelo de datos a las fortalezas de cada motor.
