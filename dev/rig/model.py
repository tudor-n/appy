"""A model server that says what it's told to: OpenAI's chat API, streamed, on 127.0.0.1:1234. It lives
in the rig's own process, so a scenario queues replies and reads the requests as plain objects."""
import collections
import json
import select
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 1234


@dataclass
class Reply:
    text: str = ""
    tool: tuple[str, dict] | None = None  # called after the text
    first: float = 0.15  # seconds until the first word
    cps: float = 160.0  # characters a second after that
    status: int = 200  # another one: refused with it
    hang_at: int | None = None  # characters after which it goes silent, the connection open
    drop_at: int | None = None  # characters after which the connection breaks
    pause: tuple[int, float] | None = None  # after so many characters, silent for so many seconds


@dataclass
class Request:
    at: float
    body: dict
    side: bool  # not a turn: the warm-up, a judge, a summary
    reply: Reply | None = None
    done: float | None = None
    hung_up: float | None = None  # when Appy closed it before it was over
    sent: int = 0  # characters of the reply that went out

    @property
    def last_user(self) -> str:
        return next((m["content"] for m in reversed(self.body.get("messages", [])) if m["role"] == "user"
                     and isinstance(m["content"], str)), "")


@dataclass
class Model:
    script: collections.deque = field(default_factory=collections.deque)  # what the next turns get
    requests: list[Request] = field(default_factory=list)
    default: Reply = field(default_factory=lambda: Reply("[neutral] All right."))
    up: bool = True

    def start(self) -> None:
        model = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args): ...

            def do_GET(self):
                self._json({"object": "list", "data": [{"id": "rig-model", "object": "model"}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                request = Request(time.monotonic(), body, side=not body.get("stream"))
                model.requests.append(request)
                if request.side:
                    # nothing to judge, sort or sum up
                    return self._json(model.whole("{}" if body.get("response_format") else "Noted."))
                request.reply = reply = model.script.popleft() if model.script else model.default
                try:
                    model.stream(self, request, reply)
                except OSError:
                    request.hung_up = time.monotonic()
                    self.close_connection = True
                request.done = time.monotonic()

            def _json(self, data: dict, status: int = 200):
                raw = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        server.daemon_threads = True
        server.handle_error = lambda *_: None  # he was ended while it answered
        threading.Thread(target=server.serve_forever, daemon=True).start()

    @staticmethod
    def whole(text: str) -> dict:
        return {"id": "rig", "object": "chat.completion", "created": 0, "model": "rig-model",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
                "usage": {"prompt_tokens": 6000, "completion_tokens": 1, "total_tokens": 6001}}

    @staticmethod
    def _gone(handler, seconds: float) -> bool:
        """Wait, and say whether the other end hung up meanwhile."""
        ready, _, _ = select.select([handler.connection], [], [], max(0, seconds))
        return bool(ready) and not handler.connection.recv(1, 2)  # MSG_PEEK

    def stream(self, handler, request: Request, reply: Reply) -> None:
        def wait(seconds: float) -> None:
            until = time.monotonic() + seconds
            while (left := until - time.monotonic()) > 0:
                if self._gone(handler, min(left, 0.05)):
                    raise ConnectionResetError
        if reply.status != 200:
            return handler._json({"error": {"message": "the rig says no"}}, reply.status)

        def chunk(delta: dict, finish: str | None = None, **more) -> None:
            data = {"id": "rig", "object": "chat.completion.chunk", "created": 0, "model": "rig-model",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **more}
            raw = f"data: {json.dumps(data)}\n\n".encode()
            handler.wfile.write(b"%x\r\n%s\r\n" % (len(raw), raw))
            handler.wfile.flush()
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Transfer-Encoding", "chunked")
        handler.end_headers()
        wait(reply.first)
        for at in range(0, len(reply.text), 4):
            if reply.hang_at is not None and at >= reply.hang_at:
                wait(3600)
            if reply.drop_at is not None and at >= reply.drop_at:
                handler.close_connection = True
                handler.connection.shutdown(2)
                return
            if reply.pause and at <= reply.pause[0] < at + 4:
                wait(reply.pause[1])
            chunk({"content": reply.text[at:at + 4]})
            request.sent = min(at + 4, len(reply.text))
            wait(4 / reply.cps)
        if reply.hang_at is not None:
            wait(3600)
        if reply.tool:
            name, args = reply.tool
            chunk({"tool_calls": [{"index": 0, "id": f"call_{len(self.requests)}", "type": "function",
                                   "function": {"name": name, "arguments": json.dumps(args)}}]})
        chunk({}, "tool_calls" if reply.tool else "stop")
        usage = {"prompt_tokens": 6000, "completion_tokens": 20, "total_tokens": 6020}
        raw = f"data: {json.dumps({'id': 'rig', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'rig-model', 'choices': [], 'usage': usage})}\n\ndata: [DONE]\n\n".encode()
        handler.wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(raw), raw))
