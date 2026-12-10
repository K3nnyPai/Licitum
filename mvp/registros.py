"""Licitum – Empresas registradas desde la página web.

Lee los registros de la hoja privada (a través de la aplicación web de Apps Script, con una
clave secreta) y los convierte en perfiles iguales a los del piloto.
"""
import re

import requests

from motor import terminos


def obtener(url, clave):
    r = requests.get(url, params={"accion": "registros", "clave": clave}, timeout=60)
    r.raise_for_status()
    datos = r.json()
    if "error" in datos:
        raise RuntimeError(datos["error"])
    return datos.get("registros", [])


def _numero(v):
    if v is None or str(v).strip() == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        try:
            return float(re.sub(r"[^0-9]", "", str(v)))
        except ValueError:
            return None


GENERICAS = set("""prestamos ofrecemos realizamos vendemos comercializamos distribuimos empresa empresas entidades
entidad productos producto clientes nuestra nuestro nuestros nuestras calidad todo tipo tipos publicas publicos privadas
privados sector nacional general diferentes demas""".split())


def palabras_auto(descripcion, maximo=8):
    """Si la empresa no escribió palabras clave, se toman las palabras más informativas de su descripción."""
    vistas, salida = set(), []
    for w in terminos(descripcion):
        if len(w) < 4 or w in vistas or w in GENERICAS:
            continue
        vistas.add(w)
        salida.append(w)
        if len(salida) == maximo:
            break
    return salida


def a_perfil(reg):
    token = re.sub(r"[^a-zA-Z0-9]", "", str(reg.get("token", "")))
    palabras = [p.strip() for p in str(reg.get("palabras_clave") or "").split(",") if p.strip()]
    zonas = [z.strip() for z in str(reg.get("zonas") or "").split(",") if z.strip()] or ["TODO"]
    return {
        "id": "r_" + token,
        "token": token,
        "nombre": str(reg.get("empresa") or "Tu empresa").strip(),
        "sector": str(reg.get("sector") or "").strip(),
        "descripcion": str(reg.get("descripcion") or "").strip(),
        "palabras_clave": palabras or palabras_auto(str(reg.get("descripcion") or "")),
        "zonas": zonas,
        "valor_min": _numero(reg.get("valor_min")) or 0,
        "valor_max": _numero(reg.get("valor_max")),
        "correo": str(reg.get("correo") or "").strip(),
        "registrado": True,
    }
