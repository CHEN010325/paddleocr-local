"""Start the MLX-VLM server for programs on this computer only.

mlx_vlm.server lets every web site call it (CORS with any origin). A page in the
browser of the user could then replace the model, or have it read pictures from
this computer or its network. PaddleX is no browser, so requests that a browser
sends for a page are refused before the server sees them.
"""
import ipaddress
import json
import sys
from importlib import import_module


def refusal(headers: dict[bytes, bytes], own_host: str) -> str | None:
    host = headers.get(b"host", b"").decode("latin-1").rsplit("@", 1)[-1].lower()
    name = host[1:].partition("]")[0] if host.startswith("[") else host.partition(":")[0]
    try:
        local = ipaddress.ip_address(name).is_loopback
    except ValueError:
        local = name == "localhost"
    if not local and name != own_host.lower():
        return "This host name is not allowed"  # DNS rebinding makes a foreign name point here.
    if b"origin" in headers or headers.get(b"sec-fetch-site", b"none") not in (b"none", b"same-origin"):
        return "Requests from web pages are not allowed"
    return None


class LocalProgramsOnly:
    def __init__(self, app, own_host: str = "127.0.0.1"):
        self.app = app
        self.own_host = own_host

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            reason = refusal(dict(scope["headers"]), self.own_host)
            if reason and scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 1008, "reason": reason})
            if reason:
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"application/json")]})
                return await send({"type": "http.response.body", "body": json.dumps({"detail": reason}).encode()})
        await self.app(scope, receive, send)


def main():
    host = sys.argv[sys.argv.index("--host") + 1] if "--host" in sys.argv else "127.0.0.1"
    # The package has a module and an application with the name "app".
    import_module("mlx_vlm.server")
    # The middleware that is added last runs first, so before the one for CORS.
    sys.modules["mlx_vlm.server.app"].app.add_middleware(LocalProgramsOnly, own_host=host)
    import_module("mlx_vlm.server.cli").main()


if __name__ == "__main__":
    main()
