# Apartments Salamanca / PropertyOS

Aplicación para gestionar apartamentos, reservas, clientes, pagos, calendario, limpieza y mantenimiento. Incluye una landing pública y un CRM privado. El backend valida las operaciones y aplica permisos por organización y propietario.

## Arquitectura y repositorios

```text
Landing React ── API pública ──┐
                              Django / DRF ── PostgreSQL (Supabase)
CRM React/TypeScript ── JWT ───┘
```

| Carpeta del workspace | Función |
|---|---|
| `ApartmentsNew` | Backend Django/DRF y documentación |
| `ApartmentsLanding` | Landing definitiva, React/Vite |
| `SaaS Property Management Dashboard` | CRM definitivo, React/TypeScript/Vite |
| `Property Management System Website`, `ApartmentsNew/frontend` | Prototipos conservados; no forman parte del arranque conjunto |

Backend: https://github.com/GabrielaRiestra222/apartmentsnew

CRM: https://github.com/GabrielaRiestra222/saas-property-management-dashboard

La landing todavía no tiene remoto Git local configurado. Los tres proyectos definitivos deben entregarse con sus fuentes y archivos de bloqueo.

## Producción

| Acceso | URL |
|---|---|
| Landing | https://apartments-landing.vercel.app/ |
| CRM | https://saas-property-management-dashboard.vercel.app/login |
| Admin Django | https://apartmentsnew.vercel.app/admin/ |
| API | https://apartmentsnew.vercel.app/api/ |
| Catálogo público | https://apartmentsnew.vercel.app/api/public/properties/ |
| Contenido público | https://apartmentsnew.vercel.app/api/public/site-content/ |

Comprobación del 26/10/2026: catálogo público HTTP 200 con 13 propiedades tras reactivar Supabase; API privada anónima HTTP 401. El contenido público todavía devuelve 404: falta publicar su endpoint y comprobar la migración correspondiente. No interpretar las revisiones históricas del fallo de conexión como estado actual.

## Stack y estructura backend

Django 6, Django REST Framework, SimpleJWT, PostgreSQL, WhiteNoise y almacenamiento opcional S3 compatible. El CRM utiliza React Query, Axios, React Hook Form y Zod. Las versiones están declaradas en `requirements.txt` y los `package.json`; los frontends conservan `package-lock.json`.

```text
config/             Configuración, URLs y WSGI
users/              Usuarios, roles y JWT
organizations/      Organizaciones
properties/         Propiedades, imágenes y amenities
bookings/           Reservas y señales
clients/, payments/ Clientes y pagos
property_calendar/  Calendario y bloqueos
cleaning/           Limpiezas
maintenance/        Incidencias
accounting/         Contabilidad
faq/, sitecontent/  Contenido público y edición privada
chatbot/            Chat
integrations/       Integraciones y automatizaciones
common/             Permisos, dashboard y herramientas administrativas
scripts/            Exportador de la memoria, fuera del runtime
```

## Instalación backend

Requisitos: Python 3.12+; Node.js 20.19+ o 22.12+ y npm para los frontends. La validación local utiliza el entorno Python 3.14 existente.

Desde `ApartmentsNew`:

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Completar `.env` con una `SECRET_KEY` propia. Para desarrollo sin servicios externos, usar `DEBUG=True` y `USE_SQLITE=True`. Después:

```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver 127.0.0.1:8000
```

Producción utiliza PostgreSQL/Supabase. SQLite se conserva para desarrollo y tests; los tests locales no comprueban conectividad ni persistencia de Supabase. `start-local.sh` usa SQLite explícitamente y aplica migraciones a esa base local. No ejecutarlo para administrar producción.

## Variables de entorno

Los nombres siguientes no incluyen credenciales. Mantener todos los valores sensibles fuera del repositorio.

| Entorno | Variables |
|---|---|
| Django | `SECRET_KEY`, `DEBUG`, `USE_SQLITE`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `CORS_ALLOWED_ORIGINS` |
| PostgreSQL | `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` |
| Media opcional | `USE_S3_MEDIA`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_STORAGE_BUCKET_NAME`, `AWS_S3_REGION_NAME`, `AWS_S3_ENDPOINT_URL`, `AWS_S3_CUSTOM_DOMAIN`, `AWS_QUERYSTRING_AUTH` |
| Servicios opcionales | `ANTHROPIC_API_KEY`, `N8N_INBOUND_SECRET`, `CRM_BASE_URL`, `REDIS_URL` |
| CRM | `VITE_API_BASE_URL`, `VITE_LANDING_URL`, `VITE_CATALOG_URL` |
| Landing | `VITE_API_BASE_URL`, `VITE_MEDIA_BASE_URL` |

En producción usar `DEBUG=False`, `USE_SQLITE=False` y conexión PostgreSQL vigente. Configurar hosts y orígenes HTTPS exactos. Atención: la configuración actual conserva una regex CORS para subdominios Vercel; configurar la variable de orígenes no anula esa regex. Revisarla antes de cerrar la configuración productiva.

Las variables VITE son públicas y se incorporan durante la compilación. La API de ambos frontends debe apuntar a `https://apartmentsnew.vercel.app/api`; la base de media de la landing, al origen del backend o al almacenamiento configurado. Nunca introducir claves privadas en variables VITE.

`BOOTSTRAP_TOKEN`, `DEFAULT_ADMIN_*` y `QA_VERIFY_*` pertenecen a mecanismos administrativos existentes. No son necesarios para el arranque local y no deben utilizarse como comprobación de salud. Se conservan porque todavía están conectados al bootstrap; no ejecutarlos sin revisar su efecto sobre usuarios y migraciones. El antiguo bootstrap SQLite de Vercel solo se activa con sus variables explícitas; no es la persistencia final del proyecto.

## Frontends y arranque conjunto

Instalar desde cada carpeta hermana:

```bash
# ApartmentsLanding
npm ci
npm run dev -- --host 127.0.0.1 --port 3000

# SaaS Property Management Dashboard
npm ci
npm run dev -- --host 127.0.0.1 --port 5174
```

Para el CRM local, configurar la base API con el origen Django y sufijo `/api`. En la landing, `/api` y `/media` usan el proxy de Vite local.

Después de instalar backend y ambos frontends, el arranque conjunto desde `ApartmentsNew` es:

```bash
bash start-local.sh
```

Django: puerto 8000; landing: 3000; CRM: 5174. El admin comparte el puerto 8000 en `/admin/`. Detener con Ctrl+C.

## Roles, autenticación y uso

- **ADMIN:** administración según permisos backend; gestionar cuentas y asignar organización.
- **MANAGER:** gestión operativa del CRM.
- **OWNER:** acceso a sus propiedades y recursos permitidos por el backend.

Crear cuentas ficticias separadas desde Django Admin, asignar organización y asociar las propiedades al OWNER. No se distribuyen contraseñas ni se ejecutan importadores automáticamente. El catálogo puede estar vacío en una instalación nueva: crear y publicar una propiedad desde las herramientas de administración.

`POST /api/token/` obtiene access/refresh JWT. Axios envía Bearer y renueva el access ante 401; SimpleJWT rota el refresh. El navegador guarda ambos tokens en localStorage. Logout elimina la sesión local; no revoca automáticamente una copia externa del refresh. ProtectedRoute controla la navegación y Django valida la autorización.

Recorrido básico: crear/publicar una propiedad, localizarla en la landing, crear una reserva con fechas libres y comprobar calendario, pagos y limpieza. Verificar con OWNER que el alcance se limita a sus recursos. La integración real debe demostrarse con Network y persistencia tras recargar; no basta con mostrar una pantalla.

## Validación

Backend, usando SQLite local:

```bash
USE_SQLITE=True DEBUG=True ./venv/bin/python manage.py check
USE_SQLITE=True DEBUG=True ./venv/bin/python manage.py makemigrations --check --dry-run
USE_SQLITE=True DEBUG=True ./venv/bin/python manage.py test --noinput
```

CRM:

```bash
npm run typecheck
npm test -- --run
npm run build
```

Landing:

```bash
npm run build
```

La landing no tiene scripts propios de tests, lint o typecheck; Vite compila pero no sustituye una comprobación completa de tipos. No se han añadido herramientas nuevas para la entrega.

## Despliegue y herramientas auxiliares

Vercel aloja Django y los dos frontends como proyectos separados. Tras revisar el diff, publicar únicamente cambios aprobados. Configurar las variables en Production y recompilar los frontends si cambian sus variables VITE. Aplicar migraciones sobre PostgreSQL después de revisar `migrate --plan` y disponer de copia de seguridad. Recoger estáticos con `collectstatic --noinput`. Si se usa la caché en base de datos, crear su tabla con `createcachetable`; Redis es la alternativa configurada por entorno.

Las imágenes productivas necesitan almacenamiento persistente; no depender del filesystem temporal de Vercel. `migrate_base64_property_images` se conserva como herramienta manual de recuperación de imágenes heredadas; no se ejecuta durante el despliegue. Los importadores de notas comerciales y fotos base64 se retiraron porque no tenían referencias ni función en el runtime actual.

`scripts/export_pfm_pdf.py` genera el borrador de memoria y requiere ReportLab en un entorno de documentación separado. No es dependencia del servidor. Revisar el PDF antes de entregarlo.

Material: `ENTREGA_PFM.md`, `GUION_VIDEO_5_MIN.md` y `MEMORIA_PFM.md`. La clasificación de archivos y los resultados de esta limpieza están en `CIERRE_TECNICO_PFM.md` e `INVENTARIO_PFM.csv`.
