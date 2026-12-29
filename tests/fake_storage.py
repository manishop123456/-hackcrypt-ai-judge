"""The part of Supabase Storage the portal uses, in memory, for tests only."""

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit


class FakeStorage:
    def __init__(self, port=0, key="sb_secret_synthetic"):
        self.files, self.buckets, self.tokens = {}, {}, {}
        self.down = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def reply(self, code, body=b"", kind="application/json"):
                if not isinstance(body, bytes):
                    body = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def handle_any(self):
                data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                url = urlsplit(self.path)
                path = unquote(url.path).removeprefix("/storage/v1")
                token = parse_qs(url.query).get("token", [""])[0]
                if outer.down:
                    return self.reply(503, {"message": "down"})
                for kind in ("/object/sign/", "/object/upload/sign/"):
                    if token and path.startswith(kind):
                        if outer.tokens.get(token) != (self.command, path[len(kind) :]):
                            return self.reply(400, {"message": "bad token"})
                        if self.command == "PUT":
                            outer.files[path[len(kind) :]] = data
                            return self.reply(200, {})
                        return self.reply(200, outer.files[path[len(kind) :]], "application/octet-stream")
                if self.headers.get("apikey") != key:
                    return self.reply(400, {"message": "Unauthorized"})
                return self.server_call(path, data)

            def server_call(self, path, data):
                body = json.loads(data) if data[:1] == b"{" else {}
                if path == "/bucket":
                    if self.command == "POST":
                        outer.buckets[body["name"]] = body["public"]
                        return self.reply(200, {})
                    return self.reply(200, [dict(name=n, public=p) for n, p in outer.buckets.items()])
                for kind, method in (("/object/sign/", "GET"), ("/object/upload/sign/", "PUT")):
                    if path.startswith(kind):
                        name = path[len(kind) :]
                        if method == "GET" and name not in outer.files:
                            return self.reply(400, {"message": "Object not found"})
                        token = secrets.token_hex(8)
                        outer.tokens[token] = (method, name)
                        link = f"{kind}{name}?token={token}"
                        return self.reply(200, {"signedURL": link} if method == "GET" else {"url": link})
                if path.startswith("/object/list/"):
                    bucket, prefix = path[13:], body["prefix"]
                    base = bucket + "/" + (prefix + "/" if prefix else "")
                    found = {}
                    for name, content in outer.files.items():
                        if name.startswith(base):
                            head, _, rest = name[len(base) :].partition("/")
                            found[head] = (
                                dict(name=head, id=None)
                                if rest
                                else dict(name=head, id="x", metadata=dict(size=len(content)))
                            )
                    page = [found[n] for n in sorted(found)]
                    return self.reply(200, page[body["offset"] : body["offset"] + body["limit"]])
                name = path.removeprefix("/object/").removeprefix("authenticated/")
                if self.command == "POST":
                    outer.files[name] = data
                    return self.reply(200, {})
                if self.command == "DELETE":
                    for item in body["prefixes"]:
                        outer.files.pop(name + "/" + item, None)
                    return self.reply(200, [])
                if name not in outer.files:
                    return self.reply(400, {"message": "Object not found"})
                return self.reply(200, outer.files[name], "application/octet-stream")

            do_GET = do_POST = do_PUT = do_DELETE = handle_any

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
