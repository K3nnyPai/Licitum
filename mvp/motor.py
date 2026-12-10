"""Licitum – Motor de emparejamiento semántico entre procesos del SECOP y perfiles de empresas.

Método principal: embeddings de oraciones con un modelo multilingüe (entiende sinónimos
y frases distintas con el mismo significado). Si el modelo no se puede cargar, usa un
método de respaldo (TF-IDF de caracteres) para que el sistema nunca se detenga.
"""
import re

import numpy as np

from etl import normalizar

STOP = set("""a al algo ante antes como con contra cual cuando de del desde donde e el ella ellos en entre era es esa ese
eso esta este esto estos la las le les lo los mas me mi muy no nos o otra otro para pero por que se ser si sin sobre
su sus tal tambien te tiene todo tras tu un una uno unos y ya prestacion servicio servicios contratar contratacion
contrato objeto proceso entidad municipio departamento suministro adquisicion apoyo gestion marco realizar necesarias
necesarios desarrollo actividades bajo modalidad acuerdo segun cumplimiento demas requeridos requeridas
prestamos ofrecemos realizamos vendemos comercializamos distribuimos empresa empresas nuestra nuestro nuestros nuestras""".split())


def _raiz(palabra):
    return palabra[:6]


def terminos(texto):
    return [w for w in re.findall(r"[a-z0-9]+", normalizar(texto)) if len(w) > 2 and w not in STOP]


class Motor:
    def __init__(self, modelo, escala_emb, escala_tfidf):
        self.metodo = "tfidf"
        self.escala = escala_tfidf
        self.modelo = None
        try:
            from sentence_transformers import SentenceTransformer
            self.modelo = SentenceTransformer(modelo)
            self.metodo = "embeddings:" + modelo.split("/")[-1]
            self.escala = escala_emb
        except Exception as e:  # sin internet, sin la librería o sin memoria
            print(f"  aviso: no se pudo cargar el modelo de embeddings ({e}). Se usa TF-IDF de respaldo.")

    # --- vectores ---
    def vectores(self, textos):
        if self.modelo is not None:
            return self.modelo.encode(textos, batch_size=64, normalize_embeddings=True,
                                      show_progress_bar=False).astype(np.float32)
        raise RuntimeError("TF-IDF se calcula en conjunto con similitudes()")

    def similitudes(self, db, procesos, perfiles):
        """Matriz [perfil x proceso] con similitud coseno."""
        textos_perf = [p["descripcion"] + ". " + ", ".join(p.get("palabras_clave", [])) for p in perfiles]
        if self.modelo is None:
            from sklearn.feature_extraction.text import TfidfVectorizer
            vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), min_df=1, sublinear_tf=True)
            m = vec.fit_transform([normalizar(t) for t in textos_perf + [p["texto"] for p in procesos]])
            a, b = m[:len(perfiles)], m[len(perfiles):]
            return (a @ b.T).toarray()
        # embeddings con caché en la base de datos (solo se calculan los procesos nuevos)
        guardados = {}
        for pid, metodo, blob in db.execute("SELECT id, metodo, vector FROM embeddings"):
            if metodo == self.metodo:
                guardados[pid] = np.frombuffer(blob, dtype=np.float16).astype(np.float32)
        faltan = [p for p in procesos if p["id"] not in guardados]
        if faltan:
            print(f"  calculando embeddings de {len(faltan)} procesos nuevos…")
            vs = self.vectores([p["texto"] for p in faltan])
            db.executemany("INSERT OR REPLACE INTO embeddings (id, metodo, vector) VALUES (?,?,?)",
                           [(p["id"], self.metodo, v.astype(np.float16).tobytes()) for p, v in zip(faltan, vs)])
            db.commit()
            for p, v in zip(faltan, vs):
                guardados[p["id"]] = v
        mat_proc = np.vstack([guardados[p["id"]] for p in procesos]) if procesos else np.zeros((0, 1))
        mat_perf = self.vectores(textos_perf)
        return mat_perf @ mat_proc.T

    # --- puntaje y explicación ---
    def afinidad(self, sim):
        lo, hi = self.escala
        return int(round(100 * min(1.0, max(0.0, (sim - lo) / (hi - lo)))))


def en_zona(proceso, perfil):
    zonas = perfil.get("zonas") or ["TODO"]
    if any(normalizar(z) in ("todo", "todo el pais") for z in zonas):
        return True
    lugar = normalizar(f"{proceso.get('departamento') or ''} {proceso.get('ciudad') or ''}")
    return any(normalizar(z) in lugar for z in zonas)


def en_valor(proceso, perfil):
    v = proceso.get("valor")
    if v is None:
        return True
    lo, hi = perfil.get("valor_min") or 0, perfil.get("valor_max")
    return v >= lo and (hi is None or v <= hi)


def porque(proceso, perfil):
    """Explica en palabras simples por qué el proceso se parece al perfil."""
    claves = perfil.get("palabras_clave", []) + terminos(perfil["descripcion"])
    t_proc = {_raiz(w) for w in terminos(proceso["texto"])}
    comunes = []
    for c in claves:
        partes = terminos(c)
        if partes and all(_raiz(w) in t_proc for w in partes) and not any(normalizar(c) in normalizar(x) or normalizar(x) in normalizar(c) for x in comunes):
            comunes.append(c)
        if len(comunes) == 3:
            break
    frase = ("Coincide con " + ", ".join(f"«{c}»" for c in comunes)) if comunes else "El objeto del proceso tiene un significado parecido a lo que vende tu empresa"
    extras = []
    zonas = perfil.get("zonas") or []
    if zonas and not any(normalizar(z) == "todo" for z in zonas):
        extras.append("está en tu zona")
    if proceso.get("valor") is not None:
        extras.append("está en tu rango de valor")
    return frase + ("; " + " y ".join(extras) if extras else "") + "."


def claves_presentes(proceso, perfil):
    """Palabras clave del perfil que aparecen en el texto del proceso."""
    t_proc = {_raiz(w) for w in terminos(proceso["texto"])}
    return [c for c in perfil.get("palabras_clave", []) if terminos(c) and all(_raiz(w) in t_proc for w in terminos(c))]


def emparejar(motor, db, procesos, perfiles, umbral, peso_semantico=0.55):
    """Devuelve {perfil_id: [ {proceso..., afinidad, porque} ordenados ]}."""
    resultado = {p["id"]: [] for p in perfiles}
    if not procesos:
        return resultado
    sims = motor.similitudes(db, procesos, perfiles)
    for i, perf in enumerate(perfiles):
        for j, proc in enumerate(procesos):
            if not (en_zona(proc, perf) and en_valor(proc, perf)):
                continue
            # Afinidad híbrida: significado (embeddings) + evidencia de palabras clave del perfil.
            # Sin ninguna palabra clave, la afinidad no supera 55 y por lo tanto no genera alerta.
            sem = motor.afinidad(float(sims[i, j])) / 100
            kw = min(1.0, len(claves_presentes(proc, perf)) / 2)
            a = int(round(100 * (peso_semantico * sem + (1 - peso_semantico) * kw)))
            if a >= umbral:
                resultado[perf["id"]].append({**proc, "afinidad": a, "porque": porque(proc, perf)})
        resultado[perf["id"]].sort(key=lambda x: (-x["afinidad"], x.get("fecha_cierre") or "9999"))
    return resultado
