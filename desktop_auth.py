"""Authenticate noVNC HTTP and WebSocket requests without credentials in argv."""
import base64
import hmac
import os
from pathlib import Path
from websockify.auth_plugins import AuthenticationError

class TailnetAuth:
    def __init__(self, src=None):
        self.host = src
        secret = (Path(os.environ["CREDENTIALS_DIRECTORY"])/"password").read_text().strip()
        if len(secret) < 24:
            raise ValueError("Invalid gateway credential")
        self.auth = "Basic " + base64.b64encode(("admin:"+secret).encode()).decode()

    def authenticate(self, headers, target_host, target_port):
        if headers.get("Host") != self.host:
            raise AuthenticationError(response_code=403)
        origin = headers.get("Origin")
        if headers.get("Upgrade","").lower() == "websocket":
            if origin != "http://" + self.host:
                raise AuthenticationError(response_code=403)
        elif origin is not None and origin != "http://" + self.host:
            raise AuthenticationError(response_code=403)
        if not hmac.compare_digest(headers.get("Authorization","").encode(), self.auth.encode()):
            raise AuthenticationError(response_code=401,
                response_headers={"WWW-Authenticate": 'Basic realm="COLOSSEUM Desktop"'})
