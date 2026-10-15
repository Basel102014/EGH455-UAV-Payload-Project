"""WVIS (web visualisation & interface) subsystem: the GCS dashboard.

From main.py:
    import web
    web.start_server()     # Flask/Socket.IO on a thread, plus the shared.state bridge
"""


def start_server(host: str = "0.0.0.0", port: int | None = None):
    from . import bridge, server
    thread = server.start_server(host, port)
    bridge.start()
    return thread
