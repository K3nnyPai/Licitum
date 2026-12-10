"""Licitum – Extracción, limpieza y carga (ETL) de los procesos del SECOP II.

Fuente: datos abiertos de Colombia Compra Eficiente en datos.gov.co (API Socrata).
Los nombres de las columnas del conjunto de datos pueden cambiar, por eso cada
campo se busca entre varios nombres posibles y la primera ejecución deja en el
registro las columnas reales encontradas.
"""
import datetime as dt
import json
import os
import re
import sqlite3
import time
import unicodedata

import requests

BASE = "https://www.datos.gov.co/resource/{ds}.json"

# Campo interno -> nombres posibles en el conjunto de datos (en orden de preferencia)
CAMPOS = {
    "id":           ["id_del_proceso", "id_proceso", "proceso_de_compra", "referencia_del_proceso"],
    "referencia":   ["referencia_del_proceso", "referencia_proceso"],
    "nombre":       ["nombre_del_procedimiento", "nombre_del_proceso", "objeto_del_proceso"],
    "descripcion":  ["descripci_n_del_procedimiento", "descripcion_del_procedimiento", "descripci_n_del_proceso", "detalle_del_objeto_a_contratar"],
    "entidad":      ["entidad", "nombre_entidad", "nombre_de_la_entidad"],
    "departamento": ["departamento_entidad", "departamento", "departamento_de_la_entidad"],
    "ciudad":       ["ciudad_entidad", "ciudad", "ciudad_de_la_unidad_de"],
    "modalidad":    ["modalidad_de_contratacion", "modalidad_de_contrataci_n", "modalidad"],
    "valor":        ["precio_base", "valor_estimado", "cuantia_proceso", "valor_total_adjudicacion"],
    "fecha_pub":    ["fecha_de_publicacion_del", "fecha_de_publicacion", "fecha_de_publicacion_del_proceso", "fecha_de_ultima_publicaci"],
    "fecha_cierre": ["fecha_de_recepcion_de", "fecha_de_recepcion_de_respuestas", "fecha_de_apertura_de_respuesta", "fecha_cierre"],
    "estado":       ["estado_de_apertura_del_proceso", "estado_del_procedimiento", "estado_resumen", "fase"],
    "unspsc":       ["codigo_principal_de_categoria", "codigo_unspsc", "categoria_principal"],
    "url":          ["urlproceso", "url_proceso", "url"],
}

ESQUEMA = """
CREATE TABLE IF NOT EXISTS procesos (
  id TEXT PRIMARY KEY, referencia TEXT, nombre TEXT, descripcion TEXT, entidad TEXT,
  departamento TEXT, ciudad TEXT, modalidad TEXT, valor REAL, fecha_publicacion TEXT,
  fecha_cierre TEXT, estado TEXT, unspsc TEXT, url TEXT, texto TEXT, mipyme INTEGER,
  descargado_en TEXT);
CREATE TABLE IF NOT EXISTS embeddings (id TEXT PRIMARY KEY, metodo TEXT, vector BLOB);
CREATE TABLE IF NOT EXISTS coincidencias (
  perfil_id TEXT, proceso_id TEXT, afinidad INTEGER, porque TEXT, creado_en TEXT,
  enviado INTEGER DEFAULT 0, PRIMARY KEY (perfil_id, proceso_id));
CREATE TABLE IF NOT EXISTS corridas (
  id INTEGER PRIMARY KEY AUTOINCREMENT, fecha TEXT, descargados INTEGER, nuevos INTEGER,
  vigentes INTEGER, coincidencias INTEGER, alertas_enviadas INTEGER, metodo TEXT,
  segundos REAL, detalle TEXT);
"""


def conectar(ruta):
    os.makedirs(os.path.dirname(ruta) or ".", exist_ok=True)
    db = sqlite3.connect(ruta)
    db.executescript(ESQUEMA)
    return db


def normalizar(t):
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", t).strip()


def _get(url, params, token=None, intentos=4):
    headers = {"X-App-Token": token} if token else {}
    for i in range(intentos):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=120)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 400:
                raise ValueError(f"Consulta rechazada por la API (400): {r.text[:300]}")
            print(f"  aviso: respuesta {r.status_code}, reintento {i + 1}")
        except requests.RequestException as e:
            print(f"  aviso: error de red ({e}), reintento {i + 1}")
        time.sleep(5 * (i + 1))
    raise RuntimeError("No fue posible descargar datos del SECOP después de varios intentos.")


def detectar_columnas(dataset, token=None):
    filas = _get(BASE.format(ds=dataset), {"$limit": 5}, token)
    cols = set()
    for f in filas:
        cols |= set(f.keys())
    mapa = {k: next((c for c in opciones if c in cols), None) for k, opciones in CAMPOS.items()}
    print("Columnas encontradas en el conjunto de datos:", ", ".join(sorted(cols)))
    print("Correspondencia usada:", json.dumps(mapa, ensure_ascii=False))
    return mapa


def descargar(dataset, mapa, dias, excluir_directa=True, token=None, pagina=10000, tope=80000, actualizados_desde=None):
    """Descarga los procesos publicados en los últimos `dias` días.

    Si se indica `actualizados_desde`, descarga en cambio todos los registros que el SECOP
    actualizó desde esa fecha (campo de sistema :updated_at). Así no se pierden procesos
    que datos.gov.co publica con algunos días de retraso.
    """
    desde = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(days=dias)).strftime("%Y-%m-%dT00:00:00")
    fpub, fmod = mapa.get("fecha_pub"), mapa.get("modalidad")
    filtro_mod = f"NOT (upper({fmod}) like '%DIRECTA%')" if excluir_directa and fmod else None
    intentos_where = []
    if actualizados_desde:
        # Se limita a lo publicado en las últimas 3 semanas por si el portal recarga todo el conjunto de datos.
        reciente = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(days=21)).strftime("%Y-%m-%dT00:00:00")
        partes = [f":updated_at >= '{actualizados_desde}'", f"{fpub} >= '{reciente}'" if fpub else None, filtro_mod]
        intentos_where.append(" AND ".join(x for x in partes if x))
    f_pub = f"{fpub} >= '{desde}'" if fpub else None
    intentos_where.append(" AND ".join(x for x in [f_pub, filtro_mod] if x))
    if f_pub and filtro_mod:
        intentos_where.append(f_pub)  # si falla el filtro de modalidad, se filtra después
    url = BASE.format(ds=dataset)
    for where in intentos_where:
        try:
            filas, offset = [], 0
            while offset < tope:
                params = {"$limit": pagina, "$offset": offset}
                if where:
                    params["$where"] = where
                params["$order"] = ":id"
                lote = _get(url, params, token)
                filas.extend(lote)
                print(f"  descargadas {len(filas)} filas…")
                if len(lote) < pagina:
                    break
                offset += pagina
            print(f"  consulta usada: {where or '(sin filtro)'}")
            return filas
        except ValueError as e:
            print("  aviso:", e, "→ se intenta una consulta más simple")
    return []


def _valor(fila, campo, mapa):
    col = mapa.get(campo)
    v = fila.get(col) if col else None
    if isinstance(v, dict):
        v = v.get("url") or next(iter(v.values()), None)
    return v


def _num(v):
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _fecha(v):
    if not v:
        return None
    return str(v)[:19]


def limpiar(filas, mapa, excluir_directa=True):
    vistos, salida = set(), []
    ahora = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
    for f in filas:
        pid = _valor(f, "id", mapa)
        if not pid or pid in vistos:
            continue
        modalidad = _valor(f, "modalidad", mapa) or ""
        if excluir_directa and "directa" in normalizar(modalidad):
            continue
        nombre = (_valor(f, "nombre", mapa) or "").strip()
        desc = (_valor(f, "descripcion", mapa) or "").strip()
        if not (nombre or desc):
            continue
        vistos.add(pid)
        texto = nombre if normalizar(desc) in normalizar(nombre) else f"{nombre}. {desc}"
        if len(nombre) < 30 and desc and normalizar(desc) not in normalizar(nombre):
            nombre = f"{nombre} – {desc}" if nombre else desc
        unspsc = str(_valor(f, "unspsc", mapa) or "")
        salida.append({
            "id": str(pid), "referencia": _valor(f, "referencia", mapa), "nombre": nombre[:300],
            "descripcion": desc, "entidad": _valor(f, "entidad", mapa),
            "departamento": _valor(f, "departamento", mapa), "ciudad": _valor(f, "ciudad", mapa),
            "modalidad": modalidad, "valor": _num(_valor(f, "valor", mapa)),
            "fecha_publicacion": _fecha(_valor(f, "fecha_pub", mapa)),
            "fecha_cierre": _fecha(_valor(f, "fecha_cierre", mapa)),
            "estado": _valor(f, "estado", mapa), "unspsc": re.sub(r"^V1\.", "", unspsc),
            "url": _valor(f, "url", mapa), "texto": texto[:2000],
            "mipyme": 1 if re.search(r"mipyme|mypime|pymes?\b|limitad[ao] a", normalizar(texto)) else 0,
            "descargado_en": ahora,
        })
    return salida


def guardar(db, procesos):
    """Inserta o actualiza los procesos. Devuelve cuántos son nuevos."""
    existentes = {r[0] for r in db.execute("SELECT id FROM procesos")}
    cols = ["id", "referencia", "nombre", "descripcion", "entidad", "departamento", "ciudad", "modalidad",
            "valor", "fecha_publicacion", "fecha_cierre", "estado", "unspsc", "url", "texto", "mipyme", "descargado_en"]
    db.executemany(
        f"INSERT OR REPLACE INTO procesos ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
        [[p[c] for c in cols] for p in procesos])
    db.commit()
    return sum(1 for p in procesos if p["id"] not in existentes)


def depurar(db, dias_conservar):
    limite = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(days=dias_conservar)).strftime("%Y-%m-%dT%H:%M:%S")
    viejos = [r[0] for r in db.execute("SELECT id FROM procesos WHERE fecha_publicacion < ?", (limite,))]
    for tabla, col in (("embeddings", "id"), ("coincidencias", "proceso_id"), ("procesos", "id")):
        db.executemany(f"DELETE FROM {tabla} WHERE {col} = ?", [(i,) for i in viejos])
    db.commit()
    return len(viejos)


def vigentes(db, dias_sin_cierre, solo_con_cierre=True):
    """Procesos abiertos: con fecha de cierre futura (y, si se permite, los sin fecha publicados hace poco)."""
    ahora = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")
    limite_pub = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(days=dias_sin_cierre)).strftime("%Y-%m-%dT%H:%M:%S")
    filas = db.execute(
        """SELECT * FROM procesos WHERE
             (fecha_cierre IS NOT NULL AND fecha_cierre >= ?)
          OR (? = 0 AND fecha_cierre IS NULL AND fecha_publicacion >= ?)""", (ahora, 1 if solo_con_cierre else 0, limite_pub)).fetchall()
    cols = [d[0] for d in db.execute("SELECT * FROM procesos LIMIT 0").description]
    salida = []
    for f in filas:
        p = dict(zip(cols, f))
        est = normalizar(p.get("estado"))
        if any(x in est for x in ("cerrado", "cancelado", "adjudicado", "desierto", "terminado", "suspendido")):
            continue
        if "prueba" in normalizar(p.get("modalidad")) or re.search(r"\bprueba\b", normalizar(p.get("nombre"))):
            continue
        salida.append(p)
    return salida
