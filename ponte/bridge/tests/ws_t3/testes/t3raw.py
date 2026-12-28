#!/usr/bin/env python3
"""Cliente WebSocket/RPC minimo para o T3 real nas provas (outro cliente, como o app)."""
import base64
import hashlib
import json
import os
import socket
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fake_t3 as ft

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _mask(payload, key):
    return bytes(payload[i] ^ key[i & 3] for i in range(len(payload)))


class T3Client:
    def __init__(self, port, token, timeout=10.0):
        self.sock = socket.create_connection(("127.0.0.1", int(port)), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            "GET /ws?orchestrationProtocol=2 HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            f"Authorization: Bearer {token}\r\n\r\n"
        ).encode()
        self.sock.sendall(req)
        data = b""
        while b"\r\n\r\n" not in data:
            d = self.sock.recv(4096)
            if not d:
                raise RuntimeError("handshake fechou")
            data += d
        head, rest = data.split(b"\r\n\r\n", 1)
        head_s = head.decode("latin1")
        if " 101 " not in head_s.split("\r\n")[0]:
            raise RuntimeError("handshake recusado: " + head_s.split("\r\n")[0])
        expect = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        hdrs = {}
        for line in head_s.split("\r\n")[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                hdrs[k.lower().strip()] = v.strip()
        if hdrs.get("sec-websocket-accept") != expect:
            raise RuntimeError("accept invalido")
        self.buf = rest
        self.next_id = 1

    def send_text(self, text):
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        b0 = 0x81
        n = len(payload)
        if n < 126:
            head = bytes([b0, 0x80 | n])
        elif n <= 0xFFFF:
            head = bytes([b0, 0x80 | 126]) + struct.pack("!H", n)
        else:
            head = bytes([b0, 0x80 | 127]) + struct.pack("!Q", n)
        self.sock.sendall(head + mask + _mask(payload, mask))

    def _recv_exact(self, n):
        while len(self.buf) < n:
            d = self.sock.recv(65536)
            if not d:
                raise RuntimeError("conexao fechada")
            self.buf += d
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv_frame(self):
        h = self._recv_exact(2)
        b0, b1 = h[0], h[1]
        opcode = b0 & 0x0F
        masked = (b1 & 0x80) != 0
        ln = b1 & 0x7F
        if ln == 126:
            ln = struct.unpack("!H", self._recv_exact(2))[0]
        elif ln == 127:
            ln = struct.unpack("!Q", self._recv_exact(8))[0]
        mask = self._recv_exact(4) if masked else None
        payload = self._recv_exact(ln) if ln else b""
        if mask:
            payload = _mask(payload, mask)
        return opcode, payload

    def send_request(self, tag, payload):
        rid = str(self.next_id)
        self.next_id += 1
        msg = {"_tag": "Request", "id": rid, "tag": tag, "headers": [], "payload": payload}
        self.send_text(json.dumps(msg, ensure_ascii=False))
        return rid

    def wait_exit(self, rid, timeout=10.0):
        self.sock.settimeout(timeout)
        while True:
            opcode, payload = self.recv_frame()
            if opcode == 8:
                raise RuntimeError("servidor fechou")
            if opcode == 9:
                self.sock.sendall(b"\x8a\x80" + os.urandom(4))
                continue
            if opcode != 1:
                continue
            obj = json.loads(payload.decode("utf-8"))
            items = obj if isinstance(obj, list) else [obj]
            for it in items:
                if it.get("_tag") == "Defect":
                    return {"_tag": "Defect", "raw": it}
                if it.get("_tag") == "Exit" and str(it.get("requestId")) == rid:
                    return it
                if it.get("_tag") == "Chunk" and str(it.get("requestId")) == rid:
                    continue
                if it.get("_tag") == "Chunk" and str(it.get("requestId")) != rid:
                    continue

    def rpc(self, tag, payload, timeout=10.0):
        rid = self.send_request(tag, payload)
        it = self.wait_exit(rid, timeout=timeout)
        if it.get("_tag") == "Defect":
            return False, it
        ex = it.get("exit") or {}
        if ex.get("_tag") == "Success":
            return True, ex.get("value")
        return False, ex

    def projection(self, thread_id, timeout=10.0):
        return self.rpc("orchestration.getThreadProjection",
                        {"threadId": thread_id, "fields": ["runtimeRequests", "turnItems"]},
                        timeout=timeout)

    def dispatch(self, command, timeout=10.0):
        return self.rpc("orchestration.dispatchCommand", command, timeout=timeout)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
