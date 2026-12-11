"""
Interfaz Gráfica de Escritorio (Tkinter / ttk) del Orquestador Políglota Multi-Agente.

Características principales:
- Carga de archivos `.sql`, carga rápida de script demo y editor SQL editable con scroll.
- Control de volumen validado (`Spinbox` 1..50 registros por tabla).
- Ejecución del pipeline de 6 fases en hilo secundario (`threading.Thread`) sin bloquear la UI.
- Diagnóstico en vivo de los 5 contenedores Docker.
- Visor por pestañas (`ttk.Notebook`) con:
    1. Consola y Auditoría
    2. SQL Corregido y Resultados (con botón para guardar/descargar `.sql` corregido)
    3. MongoDB
    4. Apache Cassandra
    5. Neo4j (con enlace directo clicable a http://localhost:7474)
"""

import json
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any, Dict, Optional

from config import (
    BASE_DIR,
    DEFAULT_REGISTROS_TABLA,
    MAX_REGISTROS_TABLA,
    MIN_REGISTROS_TABLA,
    NEO4J_BROWSER_URL,
)
from db_connections import verificar_estado_contenedores
from motor_agentes import ejecutar_pipeline_completo

EJEMPLO_DEMO = """-- Script PostgreSQL de demostración (3 tablas con PK/FK, procedimiento y 2 errores deliberados)
CREATE TABLE clientes (
    id SERIAL PRIMARY KEY,
    nombre VARCHAR(100) NOT NULL,
    email VARCHAR(120) UNIQUE NOT NULL,
    ciudad VARCHAR(80) NOT NULL
);

CREATE TABLE productos (
    id SERIAL PRIMARY KEY,
    nombre VARCHAR(120) NOT NULL,
    categoria VARCHAR(60) NOT NULL,
    precio NUMERIC(10, 2) NOT NULL CHECK (precio > 0)
);

CREATE TABLE pedidos (
    id SERIAL PRIMARY KEY,
    cliente_id INT NOT NULL REFERENCES clientes(id),
    producto_id INT NOT NULL REFERENCES productos(id),
    cantidad INT NOT NULL CHECK (cantidad > 0),
    total NUMERIC(10, 2) NOT NULL
    -- Error deliberado 1: falta coma antes de la columna estado
    estado VARCHAR(30) DEFAULT 'PENDIENTE'
);

CREATE OR REPLACE PROCEDURE aprobar_pedido(p_id INT)
LANGUAGE plpgsql
AS $$
BEGIN
    -- Error deliberado 2: nombre de columna inexistente ('estatus' en lugar de 'estado')
    UPDATE pedidos SET estatus = 'APROBADO' WHERE id = p_id;
END;
$$;

CALL aprobar_pedido(1);

SELECT c.nombre AS cliente, c.ciudad, pr.nombre AS producto, p.cantidad, p.total, p.estado
FROM pedidos p
JOIN clientes c ON c.id = p.cliente_id
JOIN productos pr ON pr.id = p.producto_id
ORDER BY p.id;
"""


class AplicacionPoliglota(tk.Tk):
    """Ventana principal del Orquestador Políglota con Agentes IA."""

    def __init__(self) -> None:
        super().__init__()
        self.title("Orquestador Políglota Multi-Agente (SQL → MongoDB + Cassandra + Neo4j)")
        self.geometry("1220x820")
        self.minsize(980, 680)

        self.sql_corregido_actual: str = ""
        self.nombre_archivo_actual: str = "script"
        self.en_ejecucion: bool = False

        self._configurar_estilos()
        self._construir_interfaz()

    # --------------------------------------------------------------------------
    # ESTILOS Y CONSTRUCCIÓN DE INTERFAZ
    # --------------------------------------------------------------------------
    def _configurar_estilos(self) -> None:
        self.style = ttk.Style(self)
        temas = self.style.theme_names()
        if "clam" in temas:
            self.style.theme_use("clam")

        bg_base = "#F4F6F9"
        bg_header = "#1E293B"
        acento = "#2563EB"
        acento_hover = "#1D4ED8"
        texto_oscuro = "#0F172A"

        self.configure(bg=bg_base)
        self.style.configure("TFrame", background=bg_base)
        self.style.configure("TLabel", background=bg_base, foreground=texto_oscuro, font=("Segoe UI", 9))
        self.style.configure(
            "Header.TFrame",
            background=bg_header,
        )
        self.style.configure(
            "HeaderTitle.TLabel",
            background=bg_header,
            foreground="#FFFFFF",
            font=("Segoe UI", 13, "bold"),
        )
        self.style.configure(
            "HeaderSub.TLabel",
            background=bg_header,
            foreground="#CBD5E1",
            font=("Segoe UI", 9),
        )
        self.style.configure(
            "TLabelframe",
            background=bg_base,
            foreground=texto_oscuro,
        )
        self.style.configure(
            "TLabelframe.Label",
            background=bg_base,
            foreground="#1E293B",
            font=("Segoe UI", 9, "bold"),
        )
        self.style.configure(
            "Accent.TButton",
            background=acento,
            foreground="#FFFFFF",
            font=("Segoe UI", 9, "bold"),
            padding=(12, 6),
        )
        self.style.map(
            "Accent.TButton",
            background=[("active", acento_hover), ("disabled", "#94A3B8")],
            foreground=[("disabled", "#F8FAFC")],
        )
        self.style.configure(
            "Secondary.TButton",
            padding=(10, 5),
            font=("Segoe UI", 9),
        )
        self.style.configure(
            "Status.TLabel",
            background="#E2E8F0",
            foreground="#1E293B",
            font=("Segoe UI", 9, "bold"),
            padding=(10, 4),
        )
        self.style.configure(
            "Link.TLabel",
            background=bg_base,
            foreground="#1D4ED8",
            font=("Segoe UI", 9, "underline"),
        )
        self.style.configure("TNotebook.Tab", font=("Segoe UI", 9, "bold"), padding=(12, 6))

    def _construir_interfaz(self) -> None:
        # --- ENCABEZADO SUPERIOR ---
        header = ttk.Frame(self, style="Header.TFrame", padding=(14, 10))
        header.pack(fill=tk.X)

        ttk.Label(
            header,
            text="Orquestador Políglota Multi-Agente — Bases de Datos II",
            style="HeaderTitle.TLabel",
        ).pack(anchor=tk.W)
        ttk.Label(
            header,
            text=(
                "Detección y autocorrección SQL (MySQL / PostgreSQL en Docker) "
                "→ Poblado sintético → Migración automática a MongoDB, Apache Cassandra y Neo4j"
            ),
            style="HeaderSub.TLabel",
        ).pack(anchor=tk.W, pady=(2, 0))

        # --- BARRA DE CONTROLES ---
        barra = ttk.Frame(self, padding=(12, 10))
        barra.pack(fill=tk.X)

        self.btn_cargar = ttk.Button(
            barra,
            text="Cargar archivo .sql",
            style="Secondary.TButton",
            command=self.cargar_archivo,
        )
        self.btn_cargar.pack(side=tk.LEFT, padx=(0, 6))

        self.btn_demo = ttk.Button(
            barra,
            text="Cargar Demo",
            style="Secondary.TButton",
            command=self.cargar_demo,
        )
        self.btn_demo.pack(side=tk.LEFT, padx=(0, 6))

        self.btn_docker = ttk.Button(
            barra,
            text="Verificar Docker",
            style="Secondary.TButton",
            command=self.verificar_docker_async,
        )
        self.btn_docker.pack(side=tk.LEFT, padx=(0, 14))

        ttk.Label(barra, text="Registros por tabla (1-50):").pack(side=tk.LEFT)
        self.var_registros = tk.StringVar(value=str(DEFAULT_REGISTROS_TABLA))
        vcmd = (self.register(self._validar_spinbox_input), "%P")
        self.spin_registros = ttk.Spinbox(
            barra,
            from_=MIN_REGISTROS_TABLA,
            to=MAX_REGISTROS_TABLA,
            width=5,
            textvariable=self.var_registros,
            validate="key",
            validatecommand=vcmd,
            justify=tk.CENTER,
        )
        self.spin_registros.pack(side=tk.LEFT, padx=(6, 14))

        self.btn_ejecutar = ttk.Button(
            barra,
            text="Ejecutar Pipeline Políglota (6 Fases)",
            style="Accent.TButton",
            command=self.iniciar_pipeline,
        )
        self.btn_ejecutar.pack(side=tk.LEFT, padx=(0, 10))

        self.progreso = ttk.Progressbar(barra, mode="indeterminate", length=180)
        self.progreso.pack(side=tk.RIGHT)

        # --- PANEL DIVIDIDO VERTICAL (ARRIBA: EDITOR SQL | ABAJO: NOTEBOOK) ---
        panel = ttk.PanedWindow(self, orient=tk.VERTICAL)
        panel.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 6))

        # 1. Editor SQL de entrada
        marco_entrada = ttk.LabelFrame(
            panel,
            text="Editor de Script SQL (escribe, pega o carga un archivo .sql antes de ejecutar)",
            padding=6,
        )
        self.txt_entrada = scrolledtext.ScrolledText(
            marco_entrada,
            height=12,
            font=("Consolas", 10),
            wrap=tk.NONE,
            bg="#FFFFFF",
            fg="#0F172A",
            insertbackground="#0F172A",
            undo=True,
        )
        self.txt_entrada.pack(fill=tk.BOTH, expand=True)
        panel.add(marco_entrada, weight=1)

        # 2. Notebook de Auditoría y Resultados (5 pestañas obligatorias)
        self.notebook = ttk.Notebook(panel)

        self.txt_consola = self._crear_pestana_texto("1. Consola y Auditoría")
        self.txt_sql = self._crear_pestana_sql("2. SQL Corregido y Resultados")
        self.txt_mongo = self._crear_pestana_texto("3. MongoDB")
        self.txt_cassandra = self._crear_pestana_texto("4. Apache Cassandra")
        self.txt_neo4j = self._crear_pestana_neo4j("5. Neo4j")

        panel.add(self.notebook, weight=2)

        # --- BARRA DE ESTADO INFERIOR ---
        self.lbl_estado = ttk.Label(
            self,
            text="Listo para recibir un script SQL (MySQL o PostgreSQL).",
            style="Status.TLabel",
            anchor=tk.W,
        )
        self.lbl_estado.pack(fill=tk.X, side=tk.BOTTOM)

    def _configurar_tags_texto(self, widget: scrolledtext.ScrolledText) -> None:
        widget.tag_configure("titulo", foreground="#1D4ED8", font=("Consolas", 10, "bold"))
        widget.tag_configure("exito", foreground="#15803D", font=("Consolas", 10, "bold"))
        widget.tag_configure("error", foreground="#B91C1C", font=("Consolas", 10, "bold"))
        widget.tag_configure("consulta", foreground="#7C3AED", font=("Consolas", 10, "bold"))

    def _crear_pestana_texto(self, titulo: str) -> scrolledtext.ScrolledText:
        frame = ttk.Frame(self.notebook, padding=6)
        txt = scrolledtext.ScrolledText(
            frame,
            font=("Consolas", 10),
            state=tk.DISABLED,
            bg="#FFFFFF",
            fg="#0F172A",
            wrap=tk.WORD,
        )
        self._configurar_tags_texto(txt)
        txt.pack(fill=tk.BOTH, expand=True)
        self.notebook.add(frame, text=titulo)
        return txt

    def _crear_pestana_sql(self, titulo: str) -> scrolledtext.ScrolledText:
        frame = ttk.Frame(self.notebook, padding=6)

        barra_sql = ttk.Frame(frame)
        barra_sql.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(
            barra_sql,
            text="Script SQL validado en Docker y resultados ejecutados en el motor relacional:",
        ).pack(side=tk.LEFT)

        self.btn_guardar_sql = ttk.Button(
            barra_sql,
            text="Guardar / Descargar SQL Corregido",
            style="Secondary.TButton",
            command=self.guardar_sql_corregido,
            state=tk.DISABLED,
        )
        self.btn_guardar_sql.pack(side=tk.RIGHT)

        txt = scrolledtext.ScrolledText(
            frame,
            font=("Consolas", 10),
            state=tk.DISABLED,
            bg="#FFFFFF",
            fg="#0F172A",
            wrap=tk.WORD,
        )
        self._configurar_tags_texto(txt)
        txt.pack(fill=tk.BOTH, expand=True)
        self.notebook.add(frame, text=titulo)
        return txt

    def _crear_pestana_neo4j(self, titulo: str) -> scrolledtext.ScrolledText:
        frame = ttk.Frame(self.notebook, padding=6)

        barra_neo = ttk.Frame(frame)
        barra_neo.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(barra_neo, text="Visualización interactiva del grafo en Neo4j Browser:").pack(
            side=tk.LEFT
        )

        enlace = ttk.Label(
            barra_neo,
            text=NEO4J_BROWSER_URL,
            style="Link.TLabel",
            cursor="hand2",
        )
        enlace.pack(side=tk.LEFT, padx=(6, 12))
        enlace.bind("<Button-1>", lambda _e: webbrowser.open(NEO4J_BROWSER_URL))

        ttk.Button(
            barra_neo,
            text="Abrir Neo4j Browser",
            style="Secondary.TButton",
            command=lambda: webbrowser.open(NEO4J_BROWSER_URL),
        ).pack(side=tk.RIGHT)

        txt = scrolledtext.ScrolledText(
            frame,
            font=("Consolas", 10),
            state=tk.DISABLED,
            bg="#FFFFFF",
            fg="#0F172A",
            wrap=tk.WORD,
        )
        self._configurar_tags_texto(txt)
        txt.pack(fill=tk.BOTH, expand=True)
        self.notebook.add(frame, text=titulo)
        return txt

    # --------------------------------------------------------------------------
    # VALIDACIONES Y UTILIDADES DE UI SEGURAS PARA HILOS
    # --------------------------------------------------------------------------
    def _validar_spinbox_input(self, nuevo_valor: str) -> bool:
        if nuevo_valor == "":
            return True
        if not nuevo_valor.isdigit():
            return False
        valor = int(nuevo_valor)
        return 0 <= valor <= MAX_REGISTROS_TABLA

    def _obtener_registros_validos(self) -> Optional[int]:
        raw = self.var_registros.get().strip()
        if not raw.isdigit():
            messagebox.showwarning(
                "Volumen inválido",
                f"Ingresa un número entero entre {MIN_REGISTROS_TABLA} y {MAX_REGISTROS_TABLA}.",
            )
            return None
        val = int(raw)
        if not (MIN_REGISTROS_TABLA <= val <= MAX_REGISTROS_TABLA):
            messagebox.showwarning(
                "Volumen fuera de rango",
                f"La cantidad de registros por tabla debe estar entre "
                f"{MIN_REGISTROS_TABLA} y {MAX_REGISTROS_TABLA}.",
            )
            return None
        return val

    def _escribir_texto(
        self,
        widget: scrolledtext.ScrolledText,
        contenido: str,
        limpiar: bool = True,
        tag: Optional[str] = None,
    ) -> None:
        widget.config(state=tk.NORMAL)
        if limpiar:
            widget.delete("1.0", tk.END)
        if tag:
            widget.insert(tk.END, contenido, tag)
        else:
            widget.insert(tk.END, contenido)
        widget.see(tk.END)
        widget.config(state=tk.DISABLED)

    def log_seguro(self, mensaje: str) -> None:
        tag: Optional[str] = None
        if mensaje.startswith("[ERROR") or "Error" in mensaje:
            tag = "error"
        elif "COMPLETADO CON ÉXITO" in mensaje:
            tag = "exito"
        elif mensaje.startswith("==="):
            tag = "titulo"
        self.after(0, lambda: self._escribir_texto(self.txt_consola, mensaje + "\n", limpiar=False, tag=tag))

    def actualizar_estado_seguro(self, mensaje: str) -> None:
        self.after(0, lambda: self.lbl_estado.config(text=mensaje))

    def _establecer_controles_activos(self, activos: bool) -> None:
        estado = tk.NORMAL if activos else tk.DISABLED
        self.btn_ejecutar.config(state=estado)
        self.btn_cargar.config(state=estado)
        self.btn_demo.config(state=estado)
        self.btn_docker.config(state=estado)
        self.spin_registros.config(state=estado)

    # --------------------------------------------------------------------------
    # ACCIONES DEL USUARIO
    # --------------------------------------------------------------------------
    def cargar_archivo(self) -> None:
        carpeta_inicial = BASE_DIR / "ejemplos_sql"
        initialdir = str(carpeta_inicial) if carpeta_inicial.exists() else str(BASE_DIR)

        ruta = filedialog.askopenfilename(
            title="Seleccionar script SQL (MySQL o PostgreSQL)",
            initialdir=initialdir,
            filetypes=[("Archivos SQL", "*.sql"), ("Todos los archivos", "*.*")],
        )
        if not ruta:
            return
        try:
            archivo = Path(ruta)
            contenido = archivo.read_text(encoding="utf-8")
            self.txt_entrada.delete("1.0", tk.END)
            self.txt_entrada.insert(tk.END, contenido)
            self.nombre_archivo_actual = archivo.stem
            self.lbl_estado.config(text=f"Archivo cargado: {archivo.name}")
        except Exception as exc:
            messagebox.showerror("Error al leer archivo", str(exc))

    def cargar_demo(self) -> None:
        self.txt_entrada.delete("1.0", tk.END)
        self.txt_entrada.insert(tk.END, EJEMPLO_DEMO)
        self.nombre_archivo_actual = "demo_postgres"
        self.lbl_estado.config(
            text="Script demo cargado (PostgreSQL con 3 tablas, procedimiento y 2 errores deliberados)."
        )

    def guardar_sql_corregido(self) -> None:
        if not self.sql_corregido_actual.strip():
            messagebox.showinfo("Sin SQL corregido", "Ejecuta el pipeline primero para generar el SQL corregido.")
            return
        ruta = filedialog.asksaveasfilename(
            title="Guardar script SQL corregido",
            defaultextension=".sql",
            initialfile=f"{self.nombre_archivo_actual}_corregido.sql",
            filetypes=[("Archivos SQL", "*.sql"), ("Todos los archivos", "*.*")],
        )
        if not ruta:
            return
        try:
            Path(ruta).write_text(self.sql_corregido_actual, encoding="utf-8")
            self.lbl_estado.config(text=f"SQL corregido guardado en: {Path(ruta).name}")
            messagebox.showinfo("Guardado exitoso", f"El script SQL corregido se guardó en:\n{ruta}")
        except Exception as exc:
            messagebox.showerror("Error al guardar", str(exc))

    def verificar_docker_async(self) -> None:
        if self.en_ejecucion:
            return
        self.en_ejecucion = True
        self._establecer_controles_activos(False)
        self.progreso.start(10)
        self.notebook.select(0)
        self._escribir_texto(self.txt_consola, "", limpiar=True)
        self.log_seguro("=== VERIFICANDO CONECTIVIDAD DE LOS 5 CONTENEDORES DOCKER ===")
        self.lbl_estado.config(text="Comprobando estado de los 5 contenedores Docker...")

        def _worker() -> None:
            try:
                estados = verificar_estado_contenedores()
                activos = 0
                for motor, (ok, detalle) in estados.items():
                    icono = "[OK]   " if ok else "[ERROR]"
                    if ok:
                        activos += 1
                    self.log_seguro(f"{icono} {motor:<20} -> {detalle}")
                self.log_seguro(f"\nResumen: {activos}/5 motores disponibles.")
                self.actualizar_estado_seguro(f"Diagnóstico Docker finalizado: {activos}/5 motores activos.")
            except Exception as exc:
                self.log_seguro(f"[ERROR] Falló la verificación Docker: {exc}")
                self.actualizar_estado_seguro("Error al comprobar Docker.")
            finally:
                self.after(0, self._finalizar_ui_comun)

        threading.Thread(target=_worker, daemon=True).start()

    def iniciar_pipeline(self) -> None:
        if self.en_ejecucion:
            return

        sql = self.txt_entrada.get("1.0", tk.END).strip()
        if not sql:
            messagebox.showwarning(
                "Script SQL vacío",
                "Escribe, pega o carga un archivo `.sql` antes de ejecutar el pipeline.",
            )
            return

        registros = self._obtener_registros_validos()
        if registros is None:
            return

        self.en_ejecucion = True
        self.sql_corregido_actual = ""
        self.btn_guardar_sql.config(state=tk.DISABLED)
        self._establecer_controles_activos(False)
        self.progreso.start(10)
        self.lbl_estado.config(text="Iniciando pipeline multi-agente...")

        for widget in (
            self.txt_consola,
            self.txt_sql,
            self.txt_mongo,
            self.txt_cassandra,
            self.txt_neo4j,
        ):
            self._escribir_texto(widget, "", limpiar=True)

        self.notebook.select(0)

        hilo = threading.Thread(
            target=self._trabajar_en_segundo_plano,
            args=(sql, registros),
            daemon=True,
        )
        hilo.start()

    def _trabajar_en_segundo_plano(self, sql: str, registros: int) -> None:
        try:
            resultado = ejecutar_pipeline_completo(
                sql_original=sql,
                registros_por_tabla=registros,
                log=self.log_seguro,
                fase_cb=self.actualizar_estado_seguro,
            )
            self.after(0, lambda: self._mostrar_resultados(resultado))
        except Exception as exc:
            self.log_seguro(f"\n[ERROR CRÍTICO] {exc}")
            self.actualizar_estado_seguro("Pipeline detenido por error. Revisa la consola.")
            self.after(0, lambda err=str(exc): messagebox.showerror("Error en el Pipeline", err))
        finally:
            self.after(0, self._finalizar_ui_comun)

    def _finalizar_ui_comun(self) -> None:
        self.progreso.stop()
        self.en_ejecucion = False
        self._establecer_controles_activos(True)

    # --------------------------------------------------------------------------
    # RENDERIZADO DE RESULTADOS EN LAS 5 PESTAÑAS
    # --------------------------------------------------------------------------
    def _mostrar_resultados(self, res: Dict[str, Any]) -> None:
        self.sql_corregido_actual = res.get("sql_corregido", "")
        if self.sql_corregido_actual.strip():
            self.btn_guardar_sql.config(state=tk.NORMAL)

        # --- PESTAÑA 1: CONSOLA Y RESUMEN DE AUDITORÍA ---
        det = res["detalles_dialecto"]
        corr = res["info_correccion"]
        esq = res["esquema"]

        lineas_tablas = []
        for t_nombre, meta in esq["tablas"].items():
            pks = ", ".join(meta.get("pk", [])) or "Sin PK"
            cols = ", ".join(f"{c['nombre']}:{c['tipo']}" for c in meta.get("columnas", []))
            lineas_tablas.append(f"  - {t_nombre} (PK: {pks})\n      Columnas: {cols}")

        lineas_fks = [
            f"  - {r['desde_tabla']}.{r['desde_columna']}  -->  {r['hacia_tabla']}.{r['hacia_columna']}"
            for r in esq.get("relaciones", [])
        ]
        lineas_procs = [
            f"  - {p['nombre']} ({p['tipo']})" for p in esq.get("procedimientos", [])
        ]

        auditoria = (
            "\n==================== RESUMEN DE AUDITORÍA ====================\n"
            f"Dialecto detectado     : {det['dialecto'].upper()}\n"
            f"Puntaje obtenido       : MySQL = {det['puntos_mysql']} pts | PostgreSQL = {det['puntos_postgres']} pts\n"
            f"Patrones MySQL         : {', '.join(det['hallazgos_mysql']) or 'Ninguno'}\n"
            f"Patrones PostgreSQL    : {', '.join(det['hallazgos_postgres']) or 'Ninguno'}\n"
            f"Autocorrección SQL     : "
            + (
                f"Sí (corregido en {corr['intentos']} intento(s))"
                if corr["requirio_correccion"]
                else "No requerida (válido desde el inicio)"
            )
            + "\n"
            f"Orden topológico       : {' -> '.join(esq.get('orden_topologico', [])) or 'N/A'}\n\n"
            "Tablas y Llaves Primarias (information_schema):\n"
            + ("\n".join(lineas_tablas) or "  Ninguna")
            + "\n\nRelaciones Foreign Key (FK):\n"
            + ("\n".join(lineas_fks) or "  Ninguna")
            + "\n\nProcedimientos / Funciones detectados:\n"
            + ("\n".join(lineas_procs) or "  Ninguno")
            + "\n==============================================================\n"
        )
        self._escribir_texto(self.txt_consola, auditoria, limpiar=False)

        # --- PESTAÑA 2: SQL CORREGIDO Y RESULTADOS ---
        bloque_sql = (
            "=== SCRIPT SQL CORREGIDO Y VALIDADO EN DOCKER ===\n\n"
            f"{self.sql_corregido_actual}\n\n"
            "=== RESULTADOS DE CONSULTAS / PROCEDIMIENTOS EN MOTOR SQL ===\n"
        )
        for idx, item in enumerate(res.get("resultados_sql", []), start=1):
            bloque_sql += f"\n[{idx}] CONSULTA SQL:\n{item['consulta']}\n"
            if "error" in item:
                bloque_sql += f"ERROR: {item['error']}\n"
            else:
                bloque_sql += json.dumps(item["filas"], indent=2, ensure_ascii=False) + "\n"
        self._escribir_texto(self.txt_sql, bloque_sql, limpiar=True)

        # --- PESTAÑA 3: MONGODB ---
        m = res["mongodb"]
        bloque_mongo = (
            f"=== BASE DE DATOS MONGODB: `{m.get('base_datos', 'migracion_poliglota')}` ===\n\n"
            "=== JUSTIFICACIÓN DE MODELADO (EMBEBIDO VS. REFERENCIA) ===\n"
            f"{m.get('justificacion', 'Sin justificación.')}\n\n"
            "=== COLECCIONES CREADAS Y CONTEO DE DOCUMENTOS ===\n"
            f"{json.dumps(m.get('colecciones', {}), indent=2, ensure_ascii=False)}\n\n"
            "=== PIPELINES DE AGREGACIÓN EQUIVALENTES Y RESULTADOS ===\n"
        )
        for idx, q in enumerate(m.get("consultas", []), start=1):
            bloque_mongo += f"\n[{idx}] SQL ORIGINAL:\n{q['sql_original']}\n"
            bloque_mongo += f"PIPELINE MONGODB:\n{q['consulta_mongo']}\n"
            if "error" in q:
                bloque_mongo += f"ERROR: {q['error']}\n"
            else:
                bloque_mongo += json.dumps(q["resultados"], indent=2, ensure_ascii=False) + "\n"
        self._escribir_texto(self.txt_mongo, bloque_mongo, limpiar=True)

        # --- PESTAÑA 4: APACHE CASSANDRA ---
        c = res["cassandra"]
        bloque_cass = (
            f"=== KEYSPACE APACHE CASSANDRA: `{c.get('keyspace', 'migracion_poliglota')}` ===\n\n"
            "=== JUSTIFICACIÓN DE PARTITION KEYS Y DESNORMALIZACIÓN ===\n"
            f"{c.get('justificacion', 'Sin justificación.')}\n\n"
            f"=== DDL CQL GENERADO ({len(c.get('tablas', []))} tabla(s), {c.get('total_inserts', 0)} inserts) ===\n"
            + "\n\n".join(c.get("tablas", []))
            + "\n\n=== CONSULTAS CQL EQUIVALENTES Y SALIDA DE CQLSH ===\n"
        )
        for idx, q in enumerate(c.get("consultas", []), start=1):
            bloque_cass += f"\n[{idx}] SQL ORIGINAL:\n{q['sql_original']}\n"
            bloque_cass += f"CONSULTA CQL:\n{q['cql']}\n"
            if "error" in q:
                bloque_cass += f"ERROR: {q['error']}\n"
            else:
                bloque_cass += (q.get("salida_cqlsh") or "(Sin salida)") + "\n"
        self._escribir_texto(self.txt_cassandra, bloque_cass, limpiar=True)

        # --- PESTAÑA 5: NEO4J ---
        n = res["neo4j"]
        bloque_neo = (
            "=== JUSTIFICACIÓN DE MODELADO EN GRAFOS (NODOS Y RELACIONES) ===\n"
            f"{n.get('justificacion', 'Sin justificación.')}\n\n"
            "=== RESUMEN DEL GRAFO CARGADO EN NEO4J ===\n"
            f"Nodos creados      : {n.get('nodos', 0)}\n"
            f"Relaciones creadas : {n.get('relaciones', 0)}\n"
            f"Neo4j Browser      : {n.get('browser_url', NEO4J_BROWSER_URL)}\n"
            "Sugerencia visual  : Ejecuta `MATCH (n)-[r]->(m) RETURN n, r, m` en Neo4j Browser.\n\n"
            "=== CONSULTAS CYPHER EQUIVALENTES Y RESULTADOS ===\n"
        )
        for idx, q in enumerate(n.get("consultas", []), start=1):
            bloque_neo += f"\n[{idx}] SQL ORIGINAL:\n{q['sql_original']}\n"
            bloque_neo += f"CONSULTA CYPHER:\n{q['cypher']}\n"
            if "error" in q:
                bloque_neo += f"ERROR: {q['error']}\n"
            else:
                bloque_neo += json.dumps(q["resultados"], indent=2, ensure_ascii=False) + "\n"
        self._escribir_texto(self.txt_neo4j, bloque_neo, limpiar=True)

        self.lbl_estado.config(
            text=(
                f"Completado ({det['dialecto'].upper()} → MongoDB, Cassandra, Neo4j). "
                "Explora las 5 pestañas de resultados."
            )
        )


def main() -> None:
    app = AplicacionPoliglota()
    app.mainloop()


if __name__ == "__main__":
    main()
