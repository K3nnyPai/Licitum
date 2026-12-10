"""Licitum – Ejecución completa: descarga del SECOP → emparejamiento → alertas → panel.

Uso:
  python mvp/run.py                      # ejecución normal (la usa GitHub Actions)
  python mvp/run.py --dias 14            # fuerza descargar los últimos 14 días
  python mvp/run.py --fixture datos.json # prueba local con un archivo de ejemplo, sin internet
"""
import argparse
import datetime as dt
import json
import os
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
sys.path.insert(0, AQUI)

import alertas  # noqa: E402
import firebase_db  # noqa: E402
import registros  # noqa: E402
import etl  # noqa: E402
from motor import Motor, emparejar  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dias", type=int, default=None)
    ap.add_argument("--fixture", default=None)
    ap.add_argument("--db", default=os.path.join(RAIZ, "data", "licitum.db"))
    ap.add_argument("--panel", default=os.path.join(RAIZ, "panel", "data.json"))
    ap.add_argument("--salida", default=os.path.join(RAIZ, "salida"))
    ap.add_argument("--registros-fixture", default=None, help="archivo JSON con registros de prueba")
    ap.add_argument("--firebase-fixture", default=None, help="JSON [[uid, datos], ...] para probar sin Firebase")
    args = ap.parse_args()
    t0 = time.time()

    cfg = json.load(open(os.path.join(AQUI, "config.json"), encoding="utf-8"))
    piloto = json.load(open(os.path.join(AQUI, "perfiles.json"), encoding="utf-8"))["perfiles"]
    correos = json.loads(os.environ.get("PERFILES_CORREOS") or "{}")
    correo_prueba = correos.pop("prueba", None)

    # Empresas registradas desde la página web (hoja privada leída con clave secreta)
    reg_url, reg_clave = os.environ.get("REGISTROS_URL"), os.environ.get("REGISTROS_CLAVE")
    crudos = []
    if args.registros_fixture:
        crudos = json.load(open(args.registros_fixture, encoding="utf-8"))
    elif reg_url and reg_clave:
        try:
            crudos = registros.obtener(reg_url, reg_clave)
        except Exception as e:
            print(f"  aviso: no se pudieron leer las empresas registradas ({e}). Se sigue con el piloto.")
    registrados = [r for r in (registros.a_perfil(c) for c in crudos) if r["token"] and len(r["descripcion"]) >= 10]
    print(f"0) Empresas del piloto: {len(piloto)} · registradas en la web: {len(registrados)}")
    for r in registrados:
        r["panel_url"] = f"{cfg['url_panel']}?e={r['token']}"
        if reg_url:
            r["baja_url"] = f"{reg_url}?baja={r['token']}"
        correos[r["id"]] = r["correo"]

    # Empresas con cuenta en la app (Firebase)
    cli_fb, app_users = None, []
    url_app = cfg.get("url_app", cfg["url_panel"].replace("/panel/", "/app/"))
    sa = os.environ.get("FIREBASE_SERVICE_ACCOUNT")
    try:
        if args.firebase_fixture:
            crudos_fb = json.load(open(args.firebase_fixture, encoding="utf-8"))
        elif sa:
            cli_fb = firebase_db.conectar(sa)
            crudos_fb = firebase_db.empresas(cli_fb)
        else:
            crudos_fb = []
        app_users = [p for p in (firebase_db.a_perfil(uid, d, url_app) for uid, d in crudos_fb) if len(p["descripcion"]) >= 10]
    except Exception as e:
        print(f"  aviso: no se pudieron leer las empresas de la app ({e}). Se sigue sin ellas.")
    for r in app_users:
        if r["correo"] and not r["pausado"]:
            correos[r["id"]] = r["correo"]
    print(f"   empresas con cuenta en la app: {len(app_users)} ({sum(r['pausado'] for r in app_users)} con alertas en pausa)")
    registrados = registrados + app_users
    perfiles = piloto + registrados

    # Modo de prueba de envío: si PERFILES_CORREOS trae la llave "prueba", todos los correos van a esa
    # dirección y las oportunidades NO se marcan como enviadas (las empresas las recibirán después).
    if correo_prueba:
        print(f"   modo prueba de envío: todos los correos irán a {correo_prueba}")
        correos = {p["id"]: correo_prueba for p in perfiles}
    token = os.environ.get("SOCRATA_APP_TOKEN") or None

    db = etl.conectar(args.db)
    db.execute("CREATE TABLE IF NOT EXISTS bienvenidas (perfil_id TEXT PRIMARY KEY, fecha TEXT)")
    ya_bienvenida = {r[0] for r in db.execute("SELECT perfil_id FROM bienvenidas")}
    for r in registrados:
        r["bienvenida"] = r["id"] not in ya_bienvenida
    hay_datos = db.execute("SELECT COUNT(*) FROM procesos").fetchone()[0] > 0
    dias = args.dias or (cfg["dias_carga_diaria"] if hay_datos else cfg["dias_primera_carga"])

    # 1. Extracción
    print(f"1) Descargando procesos del SECOP II publicados en los últimos {dias} días…")
    if args.fixture:
        filas = json.load(open(args.fixture, encoding="utf-8"))
        cols = set().union(*[f.keys() for f in filas]) if filas else set()
        mapa = {k: next((c for c in ops if c in cols), None) for k, ops in etl.CAMPOS.items()}
    else:
        mapa = etl.detectar_columnas(cfg["dataset_secop2"], token)
        desde = None
        if hay_datos and not args.dias:
            ultima = db.execute("SELECT MAX(fecha) FROM corridas WHERE descargados > 0").fetchone()[0]
            if ultima:  # todo lo actualizado desde un día antes de la última descarga exitosa
                desde = (dt.datetime.fromisoformat(ultima) - dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
                print(f"   descarga incremental: registros actualizados desde {desde} (UTC)")
        filas = etl.descargar(cfg["dataset_secop2"], mapa, dias, cfg["excluir_contratacion_directa"], token,
                              actualizados_desde=desde)
    if not mapa.get("id") or not (mapa.get("nombre") or mapa.get("descripcion")):
        raise SystemExit("No se encontraron las columnas mínimas (id y nombre/descripción). Revisa el registro de columnas.")

    # 2. Limpieza y carga
    procesos = etl.limpiar(filas, mapa, cfg["excluir_contratacion_directa"])
    nuevos = etl.guardar(db, procesos)
    borrados = etl.depurar(db, cfg["dias_conservar"])
    vig = etl.vigentes(db, cfg["dias_vigencia_sin_fecha_cierre"], cfg.get("solo_con_fecha_cierre", True))
    total = db.execute("SELECT COUNT(*) FROM procesos").fetchone()[0]
    print(f"2) {len(filas)} filas descargadas → {len(procesos)} procesos válidos ({nuevos} nuevos). "
          f"En la base: {total}. Vigentes: {len(vig)}. Depurados: {borrados}.")

    # 3. Emparejamiento
    print("3) Emparejando procesos vigentes con los perfiles…")
    motor = Motor(cfg["modelo"], cfg["escala_embeddings"], cfg["escala_tfidf"])
    umbral = cfg["umbral_alerta"]
    res = emparejar(motor, db, vig, perfiles, umbral=max(30, umbral - 20), peso_semantico=cfg.get("peso_semantico", 0.55))
    for pid, lista in res.items():  # un mismo proceso publicado por lotes aparece varias veces
        vistos, unicos = set(), []
        for o in lista:
            llave = (etl.normalizar(o["nombre"])[:120], etl.normalizar(o.get("entidad")), o.get("valor"))
            if llave not in vistos:
                vistos.add(llave)
                unicos.append(o)
        res[pid] = unicos
    ahora = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
    ya = {(a, b): e for a, b, e in db.execute("SELECT perfil_id, proceso_id, enviado FROM coincidencias")}
    por_alertar = {}
    for perf in perfiles:
        lista = res[perf["id"]]
        db.executemany(
            "INSERT OR IGNORE INTO coincidencias (perfil_id, proceso_id, afinidad, porque, creado_en) VALUES (?,?,?,?,?)",
            [(perf["id"], o["id"], o["afinidad"], o["porque"], ahora) for o in lista if o["afinidad"] >= umbral])
        por_alertar[perf["id"]] = [o for o in lista if o["afinidad"] >= umbral and not ya.get((perf["id"], o["id"]))]
        print(f"   {perf['id']}: {sum(1 for o in lista if o['afinidad'] >= umbral)} sobre el umbral, "
              f"{len(por_alertar[perf['id']])} nuevas para alertar")
    # Primer correo de una empresa nueva: si aún no hay procesos muy afines, se le envían los más cercanos
    # (los mismos que ya ve en su panel), para que el primer correo nunca llegue vacío.
    for perf in registrados:
        if perf.get("bienvenida") and not por_alertar.get(perf["id"]):
            cercanas = res[perf["id"]][:5]
            if cercanas:
                por_alertar[perf["id"]] = cercanas
                perf["cercanas"] = True
    db.commit()

    # 4. Alertas
    print("4) Alertas por correo…")
    enviados, prueba = alertas.enviar(perfiles, por_alertar, cfg, os.path.join(args.salida, "correos"), correos,
                                      os.environ.get("GMAIL_USER"), os.environ.get("GMAIL_APP_PASSWORD"),
                                      os.environ.get("FORM_FEEDBACK") or None)
    for pid, ids in ([] if correo_prueba else enviados):
        db.executemany("UPDATE coincidencias SET enviado = 1 WHERE perfil_id = ? AND proceso_id = ?", [(pid, i) for i in ids])
        if pid.startswith(("r_", "f_")):
            db.execute("INSERT OR IGNORE INTO bienvenidas (perfil_id, fecha) VALUES (?, ?)", (pid, ahora))
    db.commit()
    n_alertas = 0 if correo_prueba else sum(len(ids) for _, ids in enviados)

    # 5. Registro de la corrida y datos del panel
    seg = round(time.time() - t0, 1)
    db.execute("INSERT INTO corridas (fecha, descargados, nuevos, vigentes, coincidencias, alertas_enviadas, metodo, segundos, detalle) VALUES (?,?,?,?,?,?,?,?,?)",
               (ahora, len(filas), nuevos, len(vig), sum(len(v) for v in por_alertar.values()), n_alertas, motor.metodo, seg,
                json.dumps({"modo_prueba_correo": prueba, "dias": dias}, ensure_ascii=False)))
    db.commit()
    corridas = [dict(zip(["fecha", "descargados", "nuevos", "vigentes", "coincidencias", "alertas", "metodo", "segundos"], r))
                for r in db.execute("SELECT fecha, descargados, nuevos, vigentes, coincidencias, alertas_enviadas, metodo, segundos FROM corridas ORDER BY id DESC LIMIT 30")]
    enviados_tot = db.execute("SELECT COUNT(*) FROM coincidencias WHERE enviado = 1").fetchone()[0]
    campos = ["id", "nombre", "entidad", "departamento", "ciudad", "modalidad", "valor", "fecha_publicacion",
              "fecha_cierre", "url", "mipyme", "afinidad", "porque"]
    panel = {
        "actualizado": ahora, "fuente": "SECOP II – datos.gov.co (Colombia Compra Eficiente)",
        "metodo": motor.metodo, "umbral_alerta": umbral,
        "resumen": {"procesos_en_base": total, "vigentes": len(vig), "descargados_ultima": len(filas),
                    "nuevos_ultima": nuevos, "alertas_enviadas_total": enviados_tot, "modo_prueba_correo": prueba,
                    "empresas_registradas": len(registrados)},
        "corridas": corridas,
        "perfiles": [{**{k: p[k] for k in ("id", "nombre", "sector", "descripcion", "zonas")},
                      "oportunidades": [{k: o.get(k) for k in campos} for o in res[p["id"]][: cfg["max_oportunidades_panel"]]]}
                     for p in piloto],
    }
    os.makedirs(os.path.dirname(args.panel), exist_ok=True)
    with open(args.panel, "w", encoding="utf-8") as fh:
        json.dump(panel, fh, ensure_ascii=False, indent=1)
    # Panel personal de cada empresa registrada: un archivo con nombre secreto (sin correos ni teléfonos)
    carpeta = os.path.join(os.path.dirname(args.panel), "empresas")
    os.makedirs(carpeta, exist_ok=True)
    activos = set()
    for r in registrados:
        if not r.get("token"):
            continue
        activos.add(r["token"] + ".json")
        with open(os.path.join(carpeta, r["token"] + ".json"), "w", encoding="utf-8") as fh:
            json.dump({"actualizado": ahora, "umbral_alerta": umbral, "fuente": panel["fuente"], "metodo": motor.metodo,
                       "perfil": {**{k: r[k] for k in ("nombre", "sector", "descripcion", "zonas", "palabras_clave")},
                                  "oportunidades": [{k: o.get(k) for k in campos} for o in res[r["id"]][: cfg["max_oportunidades_panel"]]]}},
                      fh, ensure_ascii=False, indent=1)
    for viejo in os.listdir(carpeta):  # empresas que se dieron de baja
        if viejo.endswith(".json") and viejo not in activos:
            os.remove(os.path.join(carpeta, viejo))
    # Panel personal de las empresas con cuenta: se escribe en Firestore (solo su dueño puede leerlo)
    plantilla_fb = os.environ.get("FORM_FEEDBACK") or None
    escritos = 0
    for r in app_users:
        datos = {"actualizado": ahora + "Z", "umbral_alerta": umbral, "fuente": panel["fuente"], "metodo": motor.metodo,
                 "perfil_id": r["id"], "perfil_actualizado": r.get("perfil_actualizado"), "feedback": plantilla_fb,
                 "oportunidades": [{k: o.get(k) for k in campos} for o in res[r["id"]][: cfg["max_oportunidades_panel"]]]}
        if cli_fb:
            try:
                firebase_db.guardar_panel(cli_fb, r["uid"], datos)
                escritos += 1
            except Exception as e:
                print(f"  aviso: no se pudo guardar el panel de {r['id']} ({e})")
        else:
            os.makedirs(os.path.join(args.salida, "paneles"), exist_ok=True)
            with open(os.path.join(args.salida, "paneles", r["uid"] + ".json"), "w", encoding="utf-8") as fh:
                json.dump(datos, fh, ensure_ascii=False, indent=1)
    if app_users:
        print(f"   paneles de la app {'guardados en Firestore' if cli_fb else 'guardados en salida/paneles (prueba)'}: "
              f"{escritos if cli_fb else len(app_users)}")
    print(f"5) Panel actualizado. Método: {motor.metodo}. Alertas enviadas: {n_alertas}"
          f"{' (modo prueba, no se envió nada)' if prueba else ''}. Tiempo: {seg} s.")


if __name__ == "__main__":
    main()
