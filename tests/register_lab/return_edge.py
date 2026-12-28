"""Switch the same loopback TCP endpoint between independent TLS listeners."""
import http.client
import select
import socket
import socketserver
import ssl
import threading
from prepare import isolated, check
from setup import authorities
from restore_copy import inventory, original


class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.create_connection((self.server.upstream,443),timeout=10) as upstream:
            pair = (self.request,upstream)
            while True:
                ready, _, _ = select.select(pair, [], [], 12)
                if not ready:
                    return
                for conn in ready:
                    data = conn.recv(65536)
                    if not data:
                        return
                    (upstream if conn is self.request else self.request).sendall(data)


def fetch(address, anchor, host, path):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=anchor+'.crt')
    with socket.create_connection(address,timeout=12) as sock, ctx.wrap_socket(sock,server_hostname=host) as tls:
        tls.sendall(f'GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode())
        with http.client.HTTPResponse(tls) as response:
            response.begin()
            check(response.status==200,'unexpected HTTP status')
            return response.read()


def main():
    isolated()
    source,target = authorities()
    def state(rel):
        return original(rel), inventory(rel), rel.live()
    exercise(source, target, state)


def exercise(source, target, state):
    before = [state(source),state(target)]
    check(before[0][1]==before[1][1],'different data')
    with socketserver.ThreadingTCPServer(('127.0.0.1',0),Relay) as relay:
        threading.Thread(target=relay.serve_forever,daemon=True).start()
        try:
            file = None
            for side in ('old','new','old'):
                relay.upstream = '127.0.0.2' if side=='old' else '127.0.0.1'
                for name,path in [('', '/'),('admin.','/healthz'),('api.','/health'),
                                  ('api.','/file/image/gallery.png'),('', '/drills/drill')]:
                    body = fetch(relay.server_address, side, name+'moninotools.ru',path)
                    if path.endswith('.png'):
                        check(body.startswith(b'\x89PNG') and (file is None or file==body),'different file')
                        file = body
                check(before==[state(source),state(target)],'state drift')
                print(side,'5/5 verified through shared entry, data, generation and containers intact',flush=True)
        finally:
            relay.shutdown()


if __name__ == '__main__':
    main()
