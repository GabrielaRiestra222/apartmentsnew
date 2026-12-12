"""Sube a producción las fotos preparadas de cada apartamento.

Uso:
    python scripts/subir_fotos_produccion.py [--dry-run] [--api URL] [--fotos CARPETA]

Para cada carpeta ``property_<id>`` de CARPETA:
  1. borra las fotos de ese apartamento cuya URL apunta a 127.0.0.1/localhost
     (se subieron desde un ordenador local y en producción no cargan);
  2. sube cada .jpg/.png/.webp a ``/api/properties/upload-image/`` (almacenamiento R2);
  3. la enlaza al apartamento con ``/api/property-images/``. La primera foto
     queda como principal si el apartamento no tiene ya una válida.

Pide usuario y contraseña por terminal; no se guardan en ningún sitio.
Solo usa la biblioteca estándar.
"""
import argparse
import getpass
import json
import mimetypes
import pathlib
import sys
import urllib.error
import urllib.request
import uuid

DEFAULT_API = 'https://apartmentsnew.vercel.app/api'
DEFAULT_FOTOS = pathlib.Path.home() / 'Desktop/PROYECTOS/fotosapartments/preparadas'
LOCAL_HOSTS = ('127.0.0.1', 'localhost')
EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}


def request(method, url, token=None, data=None, headers=None):
    headers = dict(headers or {})
    if token:
        headers['Authorization'] = f'Bearer {token}'
    if isinstance(data, dict):
        data = json.dumps(data).encode()
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = resp.read()
            return json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors='replace')[:300]
        raise SystemExit(f'{method} {url} -> {exc.code}: {detail}') from None


def multipart(fields, file_field, path):
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        )
    ctype = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
        f'filename="{path.name}"\r\nContent-Type: {ctype}\r\n\r\n'.encode()
        + path.read_bytes() + b'\r\n'
    )
    parts.append(f'--{boundary}--\r\n'.encode())
    return b''.join(parts), f'multipart/form-data; boundary={boundary}'


def is_local(url):
    return any(host in (url or '') for host in LOCAL_HOSTS)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--api', default=DEFAULT_API)
    parser.add_argument('--fotos', type=pathlib.Path, default=DEFAULT_FOTOS)
    parser.add_argument('--dry-run', action='store_true', help='muestra lo que haría sin cambiar nada')
    args = parser.parse_args()
    api = args.api.rstrip('/')

    folders = sorted(p for p in args.fotos.glob('property_*') if p.is_dir())
    if not folders:
        sys.exit(f'No hay carpetas property_<id> en {args.fotos}')

    username = input('Usuario del CRM (producción): ').strip()
    password = getpass.getpass('Contraseña: ')
    token = request('POST', f'{api}/token/', data={'username': username, 'password': password})['access']
    del password

    for folder in folders:
        pid = int(folder.name.split('_', 1)[1])
        prop = request('GET', f'{api}/properties/{pid}/', token)
        images = prop.get('images') or []
        broken = [img for img in images if is_local(img.get('image') or img.get('image_url'))]
        valid = [img for img in images if img not in broken]
        files = sorted(p for p in folder.iterdir() if p.suffix.lower() in EXTENSIONS)
        print(f"\n#{pid} {prop['title']}: {len(images)} fotos ({len(broken)} rotas) -> subir {len(files)}")

        if args.dry_run:
            continue

        for img in broken:
            request('DELETE', f"{api}/property-images/{img['id']}/", token)
        print(f'  borradas {len(broken)} fotos rotas')

        has_main = any(img.get('is_main') for img in valid)
        next_order = max((img.get('order') or 0 for img in valid), default=-1) + 1
        for i, path in enumerate(files):
            body, ctype = multipart({'property_id': pid}, 'image', path)
            uploaded = request('POST', f'{api}/properties/upload-image/', token, body, {'Content-Type': ctype})
            request('POST', f'{api}/property-images/', token, {
                'property': pid,
                'image_url': uploaded['url'],
                'order': next_order + i,
                'is_main': not has_main and i == 0,
            })
            print(f"  {path.name} -> {uploaded['url']}")

    print('\nListo.' if not args.dry_run else '\nSimulación terminada; no se ha cambiado nada.')


if __name__ == '__main__':
    main()
