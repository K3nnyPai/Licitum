"""Licitum – Empresas con cuenta en la app (Firebase).

Lee los perfiles de las empresas desde Firestore y les escribe su panel personal.
Usa una cuenta de servicio guardada en el secreto FIREBASE_SERVICE_ACCOUNT.
"""
import json

from registros import _numero, palabras_auto


def conectar(cuenta_servicio_json):
    import firebase_admin
    from firebase_admin import credentials, firestore
    cred = credentials.Certificate(json.loads(cuenta_servicio_json))
    app = firebase_admin.initialize_app(cred, name="licitum")
    return firestore.client(app)


def _iso(v):
    try:
        return v.isoformat()
    except AttributeError:
        return None


def empresas(cli):
    """Todas las empresas con cuenta: [(uid, datos)]. Las que pausaron alertas igual tienen panel."""
    return [(doc.id, doc.to_dict() or {}) for doc in cli.collection("empresas").stream()]


def a_perfil(uid, d, url_app):
    palabras = d.get("palabras_clave") or []
    if isinstance(palabras, str):
        palabras = [p.strip() for p in palabras.split(",") if p.strip()]
    descripcion = str(d.get("descripcion") or "").strip()
    return {
        "id": "f_" + uid,
        "uid": uid,
        "nombre": str(d.get("empresa") or "Tu empresa").strip(),
        "sector": str(d.get("sector") or "").strip(),
        "descripcion": descripcion,
        "palabras_clave": palabras or palabras_auto(descripcion),
        "zonas": list(d.get("zonas") or []) or ["TODO"],
        "valor_min": _numero(d.get("valor_min")) or 0,
        "valor_max": _numero(d.get("valor_max")),
        "correo": str(d.get("correo") or d.get("auth_correo") or "").strip(),
        "perfil_actualizado": _iso(d.get("actualizado")),
        "panel_url": url_app,
        "baja_url": url_app + "#cuenta",
        "pausado": d.get("activo", True) is False,
        "registrado": True,
    }


def guardar_panel(cli, uid, datos):
    cli.collection("paneles").document(uid).set(datos)
