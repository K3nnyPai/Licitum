# Licitum – Producto mínimo viable (PMV)

Sistema que revisa todos los días los procesos de contratación publicados en el **SECOP II** y avisa a cada empresa solo los que se parecen a lo que vende.

## Cómo funciona

1. **Extracción (`etl.py`)**: descarga de datos.gov.co (API Socrata, conjunto `p6dx-8zbt`) los procesos publicados en los últimos días, sin contratación directa.
2. **Limpieza y carga (`etl.py`)**: quita duplicados y registros incompletos, normaliza valores y fechas, y guarda todo en una base de datos SQLite (`data/licitum.db`).
3. **Emparejamiento (`motor.py`)**: convierte el objeto de cada proceso y la descripción de cada empresa en vectores de significado (*embeddings*) con el modelo multilingüe `paraphrase-multilingual-MiniLM-L12-v2`. Después calcula la similitud, aplica los filtros de zona y valor, y asigna una **afinidad de 0 a 100** con una explicación de **por qué** se recomienda. Si el modelo no se puede cargar, usa TF-IDF como respaldo.
4. **Alertas (`alertas.py`)**: envía por correo (Gmail) las oportunidades nuevas que superan el umbral de afinidad. Sin clave de correo funciona en modo de prueba.
5. **Panel (`../panel/`)**: página web que muestra las oportunidades vigentes de cada empresa y el registro de ejecuciones.

`run.py` ejecuta todo en orden. GitHub Actions lo corre todos los días a las 6:00 a. m. (`.github/workflows/licitum.yml`).

## Configuración

- `config.json`: días a descargar, modelo, umbral de alerta y escalas de afinidad.
- `perfiles.json`: perfiles de las empresas del piloto (sin datos de contacto).
- Secretos de GitHub (Settings → Secrets and variables → Actions):
  - `PERFILES_CORREOS`: correos de las empresas, por ejemplo `{"p1": "correo@empresa.com"}`.
  - `GMAIL_USER` y `GMAIL_APP_PASSWORD`: cuenta de Gmail y clave de aplicación para enviar las alertas.
  - `FORM_FEEDBACK` (opcional): enlace del formulario «me sirve / no me sirve».
  - `SOCRATA_APP_TOKEN` (opcional): token de datos.gov.co para tener más cuota de descarga.
