"""最小 CONNECT 代理：记录目标主机，并原样隧道（不改内容）。

用途：stub 安装器的下载地址是运行时拼的，静态看不出来；
让它走这个代理，就能看到它连了谁、下了什么（TLS 内容不解密，只记录 host/path 长度）。

    python proxy_log.py 8899 log.txt
"""

from __future__ import annotations

import selectors
import socket
import sys
import threading
from datetime import datetime


def log(path: str, message: str) -> None:
    line = f"{datetime.now():%H:%M:%S} {message}\n"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line)
    print(line, end="")


def tunnel(client: socket.socket, host: str, port: int, log_path: str) -> None:
    try:
        upstream = socket.create_connection((host, port), timeout=20)
    except OSError as exc:
        log(log_path, f"FAIL {host}:{port} {exc}")
        client.close()
        return
    log(log_path, f"TUNNEL {host}:{port}")
    sockets = [client, upstream]
    selector = selectors.DefaultSelector()
    for sock in sockets:
        sock.setblocking(False)
        selector.register(sock, selectors.EVENT_READ)
    total = 0
    try:
        while True:
            events = selector.select(timeout=60)
            if not events:
                break
            for key, _ in events:
                source = key.fileobj
                other = upstream if source is client else client
                try:
                    data = source.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    return
                total += len(data)
                try:
                    other.sendall(data)
                except OSError:
                    return
    finally:
        log(log_path, f"CLOSE {host}:{port} {total} bytes")
        selector.close()
        for sock in sockets:
            try:
                sock.close()
            except OSError:
                pass


def handle(client: socket.socket, log_path: str) -> None:
    try:
        data = client.recv(65536)
        if not data:
            return
        head, _, rest = data.partition(b"\r\n\r\n")
        first = head.split(b"\r\n")[0].decode("latin1", "ignore")
        parts = first.split()
        if len(parts) < 2:
            return
        method, target = parts[0], parts[1]
        if method.upper() == "CONNECT":
            host, _, port_text = target.partition(":")
            port = int(port_text or 443)
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if rest:
                log(log_path, f"EARLY-BYTES {len(rest)}")
            tunnel(client, host, port, log_path)
        else:
            log(log_path, f"PLAIN {method} {target[:120]}")
            # 明文 HTTP：直接转发到目标
            host, _, path = target.partition("/")
            hostname, _, port_text = host.partition(":")
            port = int(port_text or 80)
            try:
                upstream = socket.create_connection((hostname, port), timeout=20)
                upstream.sendall(data)
                while True:
                    chunk = upstream.recv(65536)
                    if not chunk:
                        break
                    client.sendall(chunk)
                upstream.close()
            except OSError as exc:
                log(log_path, f"PLAINFAIL {hostname} {exc}")
    finally:
        try:
            client.close()
        except OSError:
            pass


def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8899
    log_path = sys.argv[2] if len(sys.argv) > 2 else "proxy.log"
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen(32)
    log(log_path, f"listening on 127.0.0.1:{port}")
    while True:
        client, _ = server.accept()
        threading.Thread(target=handle, args=(client, log_path), daemon=True).start()


if __name__ == "__main__":
    raise SystemExit(main())
