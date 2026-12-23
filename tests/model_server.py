"""Loopback OpenAI-compatible test endpoint, without any changes to the Gateway."""

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


@contextmanager
def model_server():
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path in ("/v1/audio/transcriptions", "/v1/audio/speech"):
                from media_smoke import sample_wave

                speech = self.path.endswith("speech")
                assert b"synthetic-reply" in data if speech else b"RIFF" in data
                data = sample_wave() if speech else b'{"text":"transcribed fixture"}'
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav" if speech else "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            req = json.loads(data)
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            messages = req.get("messages", [])
            latest = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
            if any(
                key in str(latest)
                for key in (
                    "synthetic question",
                    "trial-",
                    "请查看",
                    "请根据这条语音",
                    "transcribed fixture",
                    "用文件回复",
                    "用语音回复",
                )
            ):
                calls.append((messages, req.get("tools") or []))
            meta = dict(id="chatcmpl-fixture", model="mock-model", created=1)
            reply = dict(role="assistant", content="synthetic-reply")
            if req.get("stream"):
                data = (
                    "".join(
                        "data: "
                        + json.dumps(
                            dict(
                                **meta,
                                object="chat.completion.chunk",
                                choices=[dict(index=0, delta=d, finish_reason=reason)],
                            )
                        )
                        + "\n\n"
                        for d, reason in [(reply, None), ({}, "stop")]
                    )
                    + "data: [DONE]\n\n"
                )
            else:
                data = json.dumps(
                    dict(
                        **meta,
                        object="chat.completion",
                        choices=[dict(index=0, message=reply, finish_reason="stop")],
                        usage=dict(prompt_tokens=10, completion_tokens=3, total_tokens=13),
                    )
                )
            self.send_response(200)
            self.send_header(
                "Content-Type", "text/event-stream" if req.get("stream") else "application/json"
            )
            self.send_header("Content-Length", str(len(data.encode())))
            self.end_headers()
            self.wfile.write(data.encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", calls
        finally:
            server.shutdown()
            thread.join()
