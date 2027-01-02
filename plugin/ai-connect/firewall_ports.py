"""Which ports the Bridge's firewall rule opens (ADR 0012). Standard library only: deploy.py loads it too.

One rule for install.sh and install.ps1 (through `installer.py ports`) and for deploy: only wss:// with
server.tls.required, only ws:// with server.tls.enabled false, both otherwise.
"""


def listen_ports(port: int, tls_port: int, required: bool) -> list[int]:
    """The ports to open. port is server.port; tls_port is server.tls.port, 0 with TLS off. Empty: nothing
    that can be told, and the caller changes no firewall rule."""
    if required:
        return [tls_port] if tls_port else []
    return [port, tls_port] if tls_port and tls_port != port else [port]
