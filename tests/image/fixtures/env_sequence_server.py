"""Servidor do WORKER_ENV_URL que muda a cada download (cenário env_refresh do portão).

    python3 env_sequence_server.py PORTA RESPOSTA1 RESPOSTA2 ...

Cada GET recebe a próxima resposta (a última se repete). Simula o JSON do lote mudando entre iterações.
"""
import http.server
import sys

PORT = int(sys.argv[1])
RESPONSES = [r.encode() for r in sys.argv[2:]]
served = 0


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        global served
        body = RESPONSES[min(served, len(RESPONSES) - 1)]
        served += 1
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


http.server.HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
