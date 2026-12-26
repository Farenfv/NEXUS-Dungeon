"""Exercise the native HTTP clients against one disposable literal-loopback sink."""
import asyncio
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
from threading import Thread
from urllib.parse import urlsplit

from app.adapters.ollama_adapter import OllamaAdapter
from app.comfy import Comfy


def test_local_narration_memory_and_image_requests_only_reach_loopback(monkeypatch):
    seen = []
    attempts = []
    picture = b'fixture-response-not-an-actual-render'
    narration = 'Private narration canary: the quay bell rings.'
    memory = 'Private memory canary: a lantern hangs by the ferry.'
    image = 'Private image canary: a small harbour.'

    class Sink(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def respond(self, content, status=200, content_type='application/json'):
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def reply(self, data):
            self.respond(json.dumps(data).encode())

        def do_GET(self):
            path = urlsplit(self.path).path
            seen.append((path, None))
            if path == '/api/ps':
                self.reply({'models': []})
            elif path == '/queue':
                self.reply({'queue_running': [], 'queue_pending': []})
            elif path == '/history/fixture':
                self.reply({'fixture': {'outputs': {'save': {'images': [
                    {'filename': 'fixture.png', 'subfolder': '', 'type': 'temp'},
                ]}}}})
            elif path == '/view':
                self.respond(picture, content_type='image/png')
            else:
                self.respond(b'Unexpected test route', 404)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            seen.append((self.path, body))
            if self.path == '/api/chat':
                self.reply({'message': {'content': 'Fixture response.'}, 'done': True, 'done_reason': 'stop'})
            elif self.path == '/prompt':
                self.reply({'prompt_id': 'fixture'})
            else:
                self.respond(b'Unexpected test route', 404)

    # On Windows the selector loop builds a local socketpair for its own wakeups.
    # Create that before guarding connect calls, then allow only the owned sink.
    with ThreadingHTTPServer(('127.0.0.1', 0), Sink) as server, asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.get_loop()
        endpoint = server.server_address
        actual_resolve = socket.getaddrinfo
        actual_connect = socket.socket.connect
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        url = f'http://127.0.0.1:{endpoint[1]}'

        def resolve(host, port, *args, **kwargs):
            assert host in ('127.0.0.1', b'127.0.0.1') and int(port) == endpoint[1]
            return actual_resolve(host, port, *args, **kwargs)

        def connect(sock, address):
            attempts.append(address)
            assert address == endpoint
            return actual_connect(sock, address)

        async def exercise():
            adapter = OllamaAdapter(url)
            chunks = [i async for i in adapter.chat_events([{'role': 'user', 'content': narration}], 'fixture:local')]
            assert ''.join(i.text for i in chunks if i.text) == 'Fixture response.'
            assert chunks[-1].done
            reply = await adapter.complete([{'role': 'user', 'content': memory}], 'fixture:local', json_mode=True)
            assert reply == 'Fixture response.'
            assert await Comfy({'comfy_url': url}).render(image, 512, 512, seed=14) == (picture, 14)

        try:
            with monkeypatch.context() as env:
                for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY'):
                    env.delenv(key, raising=False)
                env.setattr(socket, 'getaddrinfo', resolve)
                env.setattr(socket.socket, 'connect', connect)
                runner.run(asyncio.wait_for(exercise(), timeout=10))
        finally:
            server.shutdown()
            worker.join(timeout=3)
        assert not worker.is_alive()

    assert attempts and set(attempts) == {endpoint}
    assert Counter(path for path, _ in seen) == {'/api/ps': 1, '/api/chat': 2, '/prompt': 1, '/queue': 1, '/history/fixture': 1, '/view': 1}
    chats = [body for path, body in seen if path == '/api/chat']
    assert chats[0]['messages'][0]['content'] == narration and chats[0]['stream'] is True
    assert chats[1]['messages'][0]['content'] == memory and chats[1]['format'] == 'json'
    workflow = next(body['prompt'] for path, body in seen if path == '/prompt')
    assert image in json.dumps(workflow)
