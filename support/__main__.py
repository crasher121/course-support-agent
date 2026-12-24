"""Локальный чат. Один процесс и один экземпляр модели для всех вкладок."""

import argparse
import json
import secrets
from collections import OrderedDict
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .agent import Agent
from .model import LocalModel

WEB = Path(__file__).with_name("web")
ASSETS = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}


class ChatServer(HTTPServer):
    def __init__(self, port, model):
        super().__init__(("127.0.0.1", port), Handler)
        self.model = model
        self.chats = OrderedDict()

    def get_request(self):
        socket, address = super().get_request()
        socket.settimeout(5)
        return socket, address

    def chat(self, data):
        session = data.get("session")
        if not session:
            if len(self.chats) >= 12:
                _, old = self.chats.popitem(last=False)
                old.db.close()
            session = secrets.token_urlsafe(24)
            self.chats[session] = Agent(self.model)
        elif session not in self.chats:
            return {"error": "Сессия истекла. Начните новый чат."}
        self.chats.move_to_end(session)
        agent = self.chats[session]
        answer = agent.turn(
            data.get("message", ""),
            decision=data.get("decision", ""),
            ticket=data.get("ticket", ""),
        )
        return {"session": session, **asdict(answer)}


class Handler(BaseHTTPRequestHandler):
    def respond(self, payload, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path not in ASSETS:
            return self.send_error(404)
        name, kind = ASSETS[self.path]
        self.respond((WEB / name).read_bytes(), kind)

    def do_POST(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if (
            self.path != "/chat"
            or self.headers.get("Host") != host
            or self.headers.get("Origin") != "http://" + host
            or self.headers.get_content_type() != "application/json"
        ):
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 8192:
                return self.send_error(413)
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
                return self.send_error(400)
        except (ValueError, UnicodeError):
            return self.send_error(400)
        result = self.server.chat(data)
        self.respond(json.dumps(result, ensure_ascii=False).encode(), "application/json")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with ChatServer(args.port, LocalModel()) as server:
        print(
            f"Откройте http://127.0.0.1:{server.server_port} · Для выхода нажмите Ctrl+C",
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
