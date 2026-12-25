"""Single frames from a BCS "Video" (the Load Lock Cam) through the BCS API.

The API is ZeroMQ (https://bcsapi.als.lbl.gov): a plain REQ to ``host:port`` with
``b"public"`` returns the server's CURVE public key; commands then go as JSON over a
CURVE-encrypted REQ socket on ``port + 1``. ``GetVideoImage`` returns the latest frame
as a Z85-encoded JPEG. A REQ socket that times out is unusable, so every grab opens its
own sockets (a grab is ~50 ms; the exchange needs one per step, not a stream).

Blocking: call from a worker thread, never the Qt main thread.
"""
from __future__ import annotations

import json
from dataclasses import dataclass


class CameraError(RuntimeError):
    pass


@dataclass
class BcsVideoClient:
    host: str = "131.243.73.36"  # bl701scatter.als.lbl.gov
    name: str = "Load Lock Cam"
    port: int = 5577
    quality: int = 90
    timeout_ms: int = 5000

    def grab_jpeg(self) -> bytes:
        import zmq  # noqa: PLC0415 - optional at import time
        from zmq.utils import z85  # noqa: PLC0415

        ctx = zmq.Context.instance()
        key_sock = self._socket(ctx)
        try:
            key_sock.connect(f"tcp://{self.host}:{self.port}")
            key_sock.send(b"public")
            server_key = key_sock.recv()
        except zmq.ZMQError as exc:
            raise CameraError(f"BCS API at {self.host}:{self.port} did not answer: {exc}") from exc
        finally:
            key_sock.close()

        sock = self._socket(ctx)
        try:
            public, secret = zmq.curve_keypair()
            sock.curve_serverkey = server_key
            sock.curve_publickey = public
            sock.curve_secretkey = secret
            sock.connect(f"tcp://{self.host}:{self.port + 1}")
            sock.send_string(json.dumps({
                "command": "GetVideoImage", "name": self.name, "quality": self.quality,
                "type": "default", "_unused": "_unused",
            }))
            reply = json.loads(sock.recv())
        except zmq.ZMQError as exc:
            raise CameraError(f"GetVideoImage({self.name!r}) failed: {exc}") from exc
        finally:
            sock.close()

        blob = reply.get("image_blob") or {}
        length = blob.get("length") or 0
        if not length:
            reason = (reply.get("error description") or reply.get("error_description")
                      or "no image").strip()
            raise CameraError(f"BCS has no image for {self.name!r}: {reason}")
        return z85.decode(blob["blob"])[:length]

    def _socket(self, ctx):
        import zmq  # noqa: PLC0415

        sock = ctx.socket(zmq.REQ)
        sock.setsockopt(zmq.RCVTIMEO, self.timeout_ms)
        sock.setsockopt(zmq.SNDTIMEO, self.timeout_ms)
        sock.setsockopt(zmq.LINGER, 0)
        return sock
