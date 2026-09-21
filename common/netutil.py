import ipaddress
import socket
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, build_opener


def assert_public_http_url(url, allow_private=False):
    """Solo http(s), y sin apuntar a redes internas (evita SSRF)."""
    parts = urlparse(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        raise ValueError('Solo se permiten URLs http o https.')
    if allow_private:
        return
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80))
    except socket.gaierror:
        raise ValueError('No se pudo resolver el servidor de la URL.')
    for info in infos:
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ValueError('La URL apunta a una red privada.')


def open_public_url(request, timeout, allow_private=False):
    """urlopen que valida también cada redirección."""
    assert_public_http_url(request.full_url, allow_private)

    class SafeRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            assert_public_http_url(newurl, allow_private)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    return build_opener(SafeRedirect).open(request, timeout=timeout)
