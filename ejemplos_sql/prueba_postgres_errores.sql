-- ============================================================================
-- BATERÍA DE PRUEBA POSTGRESQL (Con errores deliberados para demostrar autocorrección)
-- Dominio: Plataforma Académica Online (4 tablas con PK/FK, procedimiento PL/pgSQL y JOINs)
-- Errores intencionales incluidos:
--   1. Error de sintaxis en `inscripciones`: falta una coma entre `fecha_inscripcion` y `estado`.
--   2. Error semántico en `evaluaciones`: la FK apunta a una tabla mal escrita (`inscripcion` en vez de `inscripciones`).
--   3. Error semántico en el procedimiento `certificar_inscripcion`: actualiza columna inexistente `estatus` en vez de `estado`.
-- ============================================================================

CREATE TABLE estudiantes (
    id SERIAL PRIMARY KEY,
    nombre VARCHAR(100) NOT NULL,
    correo VARCHAR(120) UNIQUE NOT NULL,
    ciudad VARCHAR(80) NOT NULL,
    activo BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE cursos (
    id SERIAL PRIMARY KEY,
    codigo VARCHAR(30) UNIQUE NOT NULL,
    titulo VARCHAR(140) NOT NULL,
    area VARCHAR(60) NOT NULL,
    creditos INT NOT NULL CHECK (creditos > 0)
);

CREATE TABLE inscripciones (
    id SERIAL PRIMARY KEY,
    estudiante_id INT NOT NULL REFERENCES estudiantes(id),
    curso_id INT NOT NULL REFERENCES cursos(id),
    fecha_inscripcion TIMESTAMPTZ NOT NULL DEFAULT NOW()
    -- ERROR DELIBERADO 1: falta coma al final de la línea anterior
    estado VARCHAR(30) NOT NULL DEFAULT 'ACTIVA'
);

CREATE TABLE evaluaciones (
    id SERIAL PRIMARY KEY,
    -- ERROR DELIBERADO 2: tabla referenciada inexistente ('inscripcion' en vez de 'inscripciones')
    inscripcion_id INT NOT NULL REFERENCES inscripcion(id),
    nombre_prueba VARCHAR(100) NOT NULL,
    nota NUMERIC(4, 2) NOT NULL CHECK (nota >= 0 AND nota <= 5),
    fecha_evaluacion TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE OR REPLACE PROCEDURE certificar_inscripcion(p_inscripcion_id INT)
LANGUAGE plpgsql
AS $$
BEGIN
    -- ERROR DELIBERADO 3: columna inexistente 'estatus' (debe ser 'estado')
    UPDATE inscripciones
    SET estatus = 'CERTIFICADA'
    WHERE id = p_inscripcion_id;
END;
$$;

CALL certificar_inscripcion(1);

-- Consulta 1: Estudiantes inscritos por curso y su estado
SELECT e.nombre AS estudiante, e.ciudad, c.titulo AS curso, c.area, i.estado
FROM inscripciones i
JOIN estudiantes e ON e.id = i.estudiante_id
JOIN cursos c ON c.id = i.curso_id
ORDER BY i.id;

-- Consulta 2: Calificaciones por estudiante y curso
SELECT e.nombre AS estudiante, c.titulo AS curso, ev.nombre_prueba, ev.nota::NUMERIC(4, 2) AS nota
FROM evaluaciones ev
JOIN inscripciones i ON i.id = ev.inscripcion_id
JOIN estudiantes e ON e.id = i.estudiante_id
JOIN cursos c ON c.id = i.curso_id
ORDER BY ev.nota DESC;
