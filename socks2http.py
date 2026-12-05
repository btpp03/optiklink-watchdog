#!/usr/bin/env python3
"""本地无认证 HTTP CONNECT 代理 → 上游带认证 SOCKS5。
Chromium 不支持 socks5 用户名密码认证，所以中转一层。
仅做 TCP CONNECT，够 Playwright 浏览网页用。
"""
import os
import select
import socket
import socketserver
import struct
import sys
import threading

UP_HOST = os.environ["PROXY_HOST"]
UP_PORT = int(os.environ["PROXY_PORT"])
UP_USER = os.environ["PROXY_USER"].encode()
UP_PASS = os.environ["PROXY_PASS"].encode()
LOCAL_PORT = int(os.environ.get("LOCAL_PROXY_PORT", "18080"))


def socks_connect(dst_host, dst_port):
    s = socket.create_connection((UP_HOST, UP_PORT), timeout=20)
    s.settimeout(20)
    s.sendall(b"\x05\x02\x00\x02")
    if s.recv(2) != b"\x05\x02":
        s.close(); raise RuntimeError("socks negotiation failed")
    s.sendall(b"\x01" + bytes([len(UP_USER)]) + UP_USER + bytes([len(UP_PASS)]) + UP_PASS)
    if s.recv(2) != b"\x01\x00":
        s.close(); raise RuntimeError("socks auth failed")
    h = dst_host.encode() if isinstance(dst_host, str) else dst_host
    s.sendall(b"\x05\x01\x00\x03" + bytes([len(h)]) + h + struct.pack(">H", dst_port))
    hdr = s.recv(4)
    if len(hdr) < 4 or hdr[1] != 0:
        s.close(); raise RuntimeError("socks connect failed: " + repr(hdr))
    if hdr[3] == 1:
        s.recv(4 + 2)
    elif hdr[3] == 3:
        n = s.recv(1)[0]
        s.recv(n + 2)
    elif hdr[3] == 4:
        s.recv(16 + 2)
    s.settimeout(None)
    return s


def pump(a, b):
    socks = [a, b]
    try:
        while True:
            r, _, _ = select.select(socks, [], [], 180)
            if not r:
                break
            for s in r:
                d = s.recv(65536)
                if not d:
                    return
                (b if s is a else a).sendall(d)
    finally:
        for s in socks:
            try: s.close()
            except Exception: pass


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(20)
        buf = b""
        while b"\r\n\r\n" not in buf:
            c = self.request.recv(4096)
            if not c: return
            buf += c
        head = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        first = head.split("\r\n")[0]
        parts = first.split()
        if len(parts) < 2: return
        method, url = parts[0], parts[1]
        try:
            if method == "CONNECT":
                host, port = url.rsplit(":", 1)
                up = socks_connect(host, int(port))
                self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                rest = buf.split(b"\r\n\r\n", 1)[1]
                if rest: up.sendall(rest)
                self.request.settimeout(None)
                pump(self.request, up)
            else:
                # absolute-form: http://host:port/path
                u = url.split("://", 1)[1]
                authority, _, path = u.partition("/")
                path = "/" + path
                host, _, port = authority.partition(":")
                port = int(port or 80)
                up = socks_connect(host, port)
                req_lines = [f"{method} {path} HTTP/1.1"] + head.split("\r\n")[1:]
                up.sendall(("\r\n".join(req_lines) + "\r\n\r\n").encode("latin-1")
                           + buf.split(b"\r\n\r\n", 1)[1])
                self.request.settimeout(None)
                pump(self.request, up)
        except Exception as exc:
            print("err", method, url[:80], repr(exc), flush=True)
            try: self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            except Exception: pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


if __name__ == "__main__":
    print(f"socks2http listening 127.0.0.1:{LOCAL_PORT} -> {UP_HOST}:{UP_PORT}", flush=True)
    Server(("127.0.0.1", LOCAL_PORT), Handler).serve_forever()
