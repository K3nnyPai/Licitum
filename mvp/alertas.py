"""Licitum – Envío de alertas por correo (Gmail).

Si no hay clave de Gmail configurada, funciona en modo de prueba: no envía nada y
guarda cada correo como archivo HTML en la carpeta salida/correos para revisarlo.
"""
import datetime as dt
import html
import os
import smtplib
import ssl
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.parse import quote


def _pesos(v):
    if v is None:
        return "Sin valor publicado"
    return "$" + f"{v:,.0f}".replace(",", ".")


def _dias(fecha):
    if not fecha:
        return None
    try:
        d = dt.datetime.fromisoformat(fecha[:19])
    except ValueError:
        return None
    return (d.date() - dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).date()).days


def _cierre(fecha):
    d = _dias(fecha)
    if d is None:
        return "Revisa la fecha de cierre en el SECOP"
    if d < 0:
        return "Ya cerró"
    if d == 0:
        return "Cierra hoy"
    return f"Cierra en {d} día{'s' if d != 1 else ''} ({fecha[:10]})"


def armar_correo(perfil, oportunidades, cfg, form_feedback=None):
    n = len(oportunidades)
    asunto = f"Licitum: {n} nueva{'s' if n != 1 else ''} oportunidad{'es' if n != 1 else ''} del SECOP para tu empresa"
    if perfil.get("bienvenida"):
        asunto = (f"Licitum: tus primeras {n} oportunidad{'es' if n != 1 else ''} del SECOP" if n
                  else "Licitum: ya estamos revisando el SECOP por ti")
    url_panel = perfil.get("panel_url") or cfg["url_panel"]
    tarjetas = []
    for o in oportunidades:
        urg = (_dias(o.get("fecha_cierre")) or 99) <= 5
        fb = ""
        if form_feedback:
            def enlace(r):
                return form_feedback.format(perfil=quote(perfil["id"]), proceso=quote(str(o["id"])), respuesta=quote(r))
            fb = (f'<p style="margin:10px 0 0;font-size:13px">¿Te sirve? '
                  f'<a href="{enlace("Me sirve")}" style="color:#0E7A55;font-weight:bold">👍 Me sirve</a> &nbsp;·&nbsp; '
                  f'<a href="{enlace("No me sirve")}" style="color:#B42318;font-weight:bold">👎 No me sirve</a></p>')
        tarjetas.append(f"""
        <div style="border:1px solid #D6DDE5;border-radius:10px;padding:14px 16px;margin:0 0 12px">
          <span style="font:bold 12px monospace;background:#DDF2E9;color:#0E7A55;padding:3px 7px;border-radius:5px">Afinidad {o['afinidad']}/100</span>
          {'<span style="font-size:12px;font-weight:bold;background:#E3ECF7;color:#123B6D;padding:3px 7px;border-radius:5px;margin-left:6px">★ Posible convocatoria para mipymes</span>' if o.get('mipyme') else ''}
          <p style="margin:8px 0 4px;font-size:15px;font-weight:bold;color:#16212E">{html.escape(o['nombre'][:220])}</p>
          <table style="font-size:13px;color:#5B6878;border-collapse:collapse">
            <tr><td style="padding:1px 10px 1px 0">Entidad</td><td style="color:#16212E">{html.escape(str(o.get('entidad') or '—'))}</td></tr>
            <tr><td style="padding:1px 10px 1px 0">Valor</td><td style="color:#16212E">{_pesos(o.get('valor'))}</td></tr>
            <tr><td style="padding:1px 10px 1px 0">Lugar</td><td style="color:#16212E">{html.escape(str(o.get('departamento') or '—'))}</td></tr>
            <tr><td style="padding:1px 10px 1px 0">Modalidad</td><td style="color:#16212E">{html.escape(str(o.get('modalidad') or '—'))}</td></tr>
            <tr><td style="padding:1px 10px 1px 0">Cierre</td><td style="color:{'#B4610B' if urg else '#16212E'};font-weight:{'bold' if urg else 'normal'}">{_cierre(o.get('fecha_cierre'))}</td></tr>
          </table>
          <p style="margin:8px 0 0;font-size:13px;color:#5B6878;border-top:1px dashed #D6DDE5;padding-top:8px"><b style="color:#16212E">¿Por qué te llegó?</b> {html.escape(o['porque'])}</p>
          {f'<p style="margin:10px 0 0"><a href="{html.escape(o["url"])}" style="background:#123B6D;color:#fff;text-decoration:none;padding:8px 14px;border-radius:8px;font-size:13px;font-weight:bold">Ver proceso en el SECOP</a></p>' if o.get('url') else ''}
          {fb}
        </div>""")
    nombre = html.escape(perfil["nombre"])
    bienvenida = (f'<p style="background:#DDF2E9;color:#0E7A55;border-radius:8px;padding:10px 12px;font-size:14px;margin:12px 0 0">'
                  f'<b>Primera revisión lista.</b> Ya analizamos el SECOP para {nombre}. Desde mañana lo revisaremos cada día a las 6:00 a. m. y te escribiremos cuando aparezcan procesos muy afines a lo que vendes.</p>') if perfil.get("bienvenida") else ""
    intro = (f"Todavía no hay procesos con afinidad alta (60 o más) para <b>{nombre}</b>, pero estos son los más cercanos a tu perfil. "
             f"Para afinar los resultados, agrega en tu panel (<i>Mi empresa</i>) las palabras con que las entidades llaman a lo que vendes:"
             if perfil.get("cercanas") and n else
             f"Hola, revisamos los procesos publicados en el SECOP y estos son los que más se parecen a lo que vende <b>{nombre}</b>:"
             if n else f"Hoy no encontramos procesos abiertos con suficiente afinidad para <b>{nombre}</b>. Te avisaremos apenas aparezcan.")
    pie = (f'Recibes este correo porque registraste tu empresa en Licitum. <a href="{html.escape(perfil["baja_url"])}" style="color:#5B6878">Darme de baja</a>.'
           if perfil.get("baja_url") else "Recibes este correo porque participaste en el piloto. Si no quieres recibir más alertas, responde este correo con la palabra «SALIR».")
    cuerpo = f"""<!doctype html><html><body style="margin:0;background:#EEF1F4;font-family:Arial,Helvetica,sans-serif">
    <div style="max-width:600px;margin:0 auto;padding:20px 14px">
      <p style="font:800 22px Arial;color:#123B6D;margin:0 0 4px">Licit<span style="color:#0E7A55">um</span></p>
      {bienvenida}
      <p style="color:#16212E;font-size:15px;margin:10px 0 16px">{intro}</p>
      {''.join(tarjetas)}
      <p style="margin:16px 0"><a href="{url_panel}" style="color:#123B6D;font-weight:bold">Ver todas tus oportunidades en tu panel →</a></p>
      <p style="font-size:11px;color:#5B6878">Licitum · Proyecto de práctica por emprendimiento, Corporación Universitaria Iberoamericana. Datos: SECOP II – datos.gov.co.
      {pie}</p>
    </div></body></html>"""
    return asunto, cuerpo


def enviar(perfiles, por_perfil, cfg, carpeta_salida, correos=None, usuario=None, clave=None, form_feedback=None):
    """Envía (o guarda en modo prueba) un correo por perfil con sus oportunidades nuevas."""
    correos = correos or {}
    modo_prueba = not (usuario and clave)
    os.makedirs(carpeta_salida, exist_ok=True)
    enviados, servidor = [], None
    try:
        for perf in perfiles:
            ops = por_perfil.get(perf["id"], [])[: cfg["max_alertas_por_correo"]]
            if not ops and not perf.get("bienvenida"):
                continue
            asunto, cuerpo = armar_correo(perf, ops, cfg, form_feedback)
            destino = correos.get(perf["id"])
            with open(os.path.join(carpeta_salida, f"correo_{perf['id']}.html"), "w", encoding="utf-8") as fh:
                fh.write(cuerpo)
            if modo_prueba or not destino:
                print(f"  [modo prueba] correo para {perf['id']} guardado ({len(ops)} oportunidades)"
                      + ("" if destino else " · sin correo configurado"))
                continue
            if servidor is None:
                servidor = smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context())
                servidor.login(usuario, clave)
            msg = MIMEMultipart("alternative")
            msg["Subject"], msg["From"], msg["To"] = asunto, f"Licitum <{usuario}>", destino
            msg["Bcc"] = usuario  # copia para el registro de evidencias
            msg.attach(MIMEText(cuerpo, "html", "utf-8"))
            servidor.sendmail(usuario, [destino, usuario], msg.as_string())
            enviados.append((perf["id"], [o["id"] for o in ops]))
            print(f"  correo enviado a {perf['id']} ({len(ops)} oportunidades)")
    finally:
        if servidor:
            servidor.quit()
    return enviados, modo_prueba
