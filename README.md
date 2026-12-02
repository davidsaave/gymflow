# GymFlow

SaaS multi-tenant para la gestión de gimnasios (prototipo académico de Ingeniería de Software).
Cada gimnasio se registra, tiene sus propios usuarios y administra socios, planes, control de
acceso (check-in) y reserva de clases. Los datos privados se consultan dentro del gimnasio autenticado.
La portada publica permite explorar gimnasios, planes y clases; las personas pueden crear una
cuenta e inscribirse a un plan, mientras los dueños administran su gimnasio desde un panel privado.

## Funcionalidades

- Registro del gimnasio (onboarding SaaS) y planes iniciales.
- Roles: `admin` (todo), `staff` (socios, check-in y clases) y `member` (portal de su membresía).
- Sitio público con información de gimnasios, planes y próximas clases.
- Perfil público editable del gimnasio con descripción, dirección, contacto y horarios.
- Inscripción de personas a un gimnasio y plan, con acceso a un portal privado de membresía.
- Socios: alta con consentimiento, edición, renovación y eliminación (derecho de supresión).
- Control de acceso: el check-in bloquea membresías vencidas y evita duplicados diarios.
- Clases: programación, reservas con cupos atómicos y cancelación.
- Panel con socios activos, vencidos, asistencias (check-ins) de los últimos 7 días y vencimientos próximos.
- Registro de auditoría de acciones relevantes.

## Ejecutar localmente

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:DATABASE_PATH = Join-Path $env:TEMP ("gymflow-demo-" + [guid]::NewGuid() + ".db")
.\.venv\Scripts\python.exe seed.py
.\.venv\Scripts\python.exe app.py
```

**macOS o Linux**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
export DATABASE_PATH="$(mktemp -d)/gymflow-demo.db"
.venv/bin/python seed.py
.venv/bin/python app.py
```

Abre http://127.0.0.1:5000. El script de demo imprime cuatro cuentas ficticias
con contraseñas generadas para la base indicada. Usa la misma terminal para
arrancar Flask con esa base. La guía de demostración y la pauta UAT están en el
paquete de entrega E4.

## Pruebas

```bash
python -m unittest discover -s tests -v
# Windows, si no se activó la venv:
# .\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Las pruebas cubren funcionalidad (altas, inscripción de miembros, check-in, renovaciones, cupos) y seguridad
(aislamiento entre gimnasios, roles, CSRF, inyección SQL, XSS, bloqueo por intentos, hashing,
cabeceras y auditoría).


## Seguridad: controles y evaluación

La matriz OWASP Top 10:2025 del paquete E4 enlaza pruebas funcionales,
análisis de dependencias y riesgos residuales. Al actualizar desde la primera etapa,
las sesiones existentes requieren volver a iniciar sesión.

## Normativa y ética

- **Ley 21.459 (delitos informáticos, Chile):** el diseño previene acceso ilícito, interceptación y
  alteración de datos mediante autenticación, control de acceso, cifrado en tránsito y auditoría.
- **Protección de datos personales (Ley 19.628 y Ley 21.719):** consentimiento registrado,
  minimización de datos y derecho de supresión (eliminación de socios).

## Estructura

```
app.py            aplicación Flask (rutas, seguridad, base de datos)
templates/        vistas HTML (Jinja2)
static/style.css  estilos
static/chatbot.js interacción y actualización periódica del chatbot
chatbot_updates/faqs.json catálogo histórico para importación explícita
tests/            pruebas automáticas
seed.py           datos de demostración
Procfile, render.yaml, requirements.txt   despliegue
```

## Chatbot y migración

Cada administrador edita el catálogo público de su gimnasio. El sitio general brinda ayuda
común y cada perfil público muestra el catálogo de ese gimnasio. En las vistas privadas el
servidor toma el gimnasio de la cuenta autenticada. El widget consulta cambios cada tres
segundos y calcula la versión con la respuesta vigente, incluidos sus planes.

Para recuperar un JSON antiguo, respalda la base y el archivo, verifica la procedencia de
cada pregunta y prepara un archivo revisado por gimnasio. Un JSON global puede contener
datos de procedencia mixta. Conserva la copia original fuera del sitio público y asigna
cada pregunta únicamente cuando puedas confirmar su gimnasio. La importación valida la
estructura, exige un gimnasio existente y protege catálogos ya guardados.

```bash
python -m flask --app app:create_app import-chatbot-faqs catalogo-revisado.json --gym-id 1
```

## Persistencia y despliegue

`DATABASE_PATH` apunta al archivo SQLite que guarda los datos, incluido el chatbot.
Usa un directorio local escribible y conserva respaldos. Gunicorn se ejecuta en Linux
con dos procesos. En Windows usa el servidor Flask para validación local. Mantén
`SECRET_KEY` estable entre procesos y reinicios del despliegue. `FORCE_HTTPS=1` activa
cookies seguras y HSTS. Habilita `TRUST_PROXY=1` solo detrás del proxy configurado.

[Render Free](https://render.com/docs/free) usa un sistema de archivos efímero y
su Postgres gratuito vence a los 30 días. El blueprint es para demostración temporal.
La alternativa gratuita verificada es la ejecución local con SQLite persistente.
Un disco de Render requiere un plan de pago. Una base gestionada externa exige una
migración del motor y validación de sus términos, disponibilidad y respaldos.

## Evidencias de validación

El paquete de entrega E4 contiene la auditoría, la matriz y el plan de pruebas,
además de los resultados de concurrencia, seguridad, carga y persistencia local.
