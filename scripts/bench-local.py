#!/usr/bin/env python3
"""Compare gateway overhead with a loopback-only deterministic SSE upstream."""
import argparse
import concurrent.futures
import contextlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import socket
import statistics
import subprocess
import tempfile
import threading
import time

parser = argparse.ArgumentParser()
parser.add_argument("--baseline", required=True)
parser.add_argument("--candidate", required=True)
parser.add_argument("--output", required=True)
parser.add_argument("--rounds", type=int, default=5)
args = parser.parse_args()
lock = threading.Lock()
seen = []
payload = {"model": "bench-model", "messages": [{"role": "system", "content": "Synthetic identity; preserve verbatim."}, {"role": "user", "content": "Synthetic benchmark."}], "stream": True, "temperature": 0.3, "max_tokens": 64, "tools": [{"type": "function", "function": {"name": "echo", "parameters": {"type": "object", "properties": {"value": {"type": "string"}}}}}]}

class QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # A downstream may close its HTTP/1.1 socket after the terminal SSE event.
        pass

class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *unused):
        pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with lock:
            seen.append({"body": body, "peer": self.client_address[1], "ua": self.headers.get("User-Agent")})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        def emit(data):
            chunk = data.encode()
            self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
            self.wfile.flush()
        time.sleep(0.020)
        emit('data: {"id":"bench","object":"chat.completion.chunk","model":"bench-model","choices":[{"index":0,"delta":{"content":"OK"},"finish_reason":null}]}\n\n')
        time.sleep(0.030)
        emit('data: {"id":"bench","object":"chat.completion.chunk","model":"bench-model","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

def call(port):
    start = time.perf_counter()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("POST", "/v1/chat/completions", json.dumps(payload), {"Content-Type": "application/json", "Authorization": "Bearer synthetic-key"})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        first = None
        text = ""
        done = False
        while line := response.readline():
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                done = True
                break
            event = json.loads(data)
            for choice in event.get("choices") or []:
                content = (choice.get("delta") or {}).get("content")
                if content:
                    if first is None:
                        first = time.perf_counter()
                    text += content
        end = time.perf_counter()
        response.read()
        if not done or text != "OK" or first is None:
            raise RuntimeError("stream contract failed")
        return {"ttft_ms": (first-start)*1000, "total_ms": (end-start)*1000, "tail_after_first_ms": (end-first)*1000}
    finally:
        conn.close()

def percentile(values, fraction):
    values = sorted(values)
    return values[min(len(values)-1, int((len(values)-1)*fraction))]

upstream = QuietServer(("127.0.0.1", 0), Upstream)
upstream.daemon_threads = True
threading.Thread(target=upstream.serve_forever, daemon=True).start()
processes = []
samples = []
try:
    with tempfile.TemporaryDirectory(prefix="hg-bench-") as tmp, contextlib.ExitStack() as stack:
        targets = {"direct": upstream.server_port}
        for name, binary, lean in [("upstream", args.baseline, False), ("hg-default", args.candidate, False), ("hg-pooled", args.candidate, False), ("hg-lean", args.candidate, True)]:
            directory = Path(tmp)/name
            directory.mkdir()
            port = free_port()
            config = {"host":"127.0.0.1", "port":port, "auth-dir":str(directory/"auths"), "api-keys":["synthetic-key"], "remote-management":{"disable-control-panel":True,"secret-key":""}, "commercial-mode":lean, "request-log":False, "logging-to-file":False, "request-retry":0, "openai-compatibility":[{"name":"bench", "base-url":f"http://127.0.0.1:{upstream.server_port}/v1", "api-key-entries":[{"api-key":"synthetic-upstream"}], "models":[{"name":"bench-model","alias":"bench-model"}]}]}
            if name in ("hg-pooled", "hg-lean"):
                config["openai-compatibility"][0]["connection-pool"] = {"enabled": True, "idle-conn-timeout": "90s", "max-idle-conns-per-host": 8}
            (directory/"config.json").write_text(json.dumps(config))
            env = {k:v for k,v in os.environ.items() if not k.startswith(("PGSTORE_","GITSTORE_","OBJECTSTORE_","REDIS_","HOME_JWT"))}
            env.update(HOME=str(directory), XDG_CONFIG_HOME=str(directory/"config"), XDG_DATA_HOME=str(directory/"data"))
            log = stack.enter_context((directory/"server.log").open("w"))
            process = subprocess.Popen([str(Path(binary).resolve()),"-local-model","-config",str(directory/"config.json")],cwd=directory,env=env,stdout=log,stderr=subprocess.STDOUT)
            processes.append(process)
            targets[name] = port
            for attempt in range(80):
                if process.poll() is not None:
                    raise RuntimeError(f"{name} exited")
                try:
                    call(port)
                    break
                except (OSError, RuntimeError):
                    time.sleep(.1)
            else:
                raise RuntimeError(f"{name} not ready")
        # Rotate order to reduce bias from warm-up and local machine load.
        rng = random.Random(42)
        for concurrency in [1, 8]:
            for round_id in range(args.rounds):
                order = list(targets)
                rng.shuffle(order)
                for name in order:
                    with lock:
                        before = len(seen)
                    start = time.perf_counter()
                    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
                        values = list(pool.map(lambda _: call(targets[name]), range(24)))
                    elapsed = time.perf_counter()-start
                    with lock:
                        captured = seen[before:]
                    for request in captured:
                        for field in ["messages", "tools", "temperature", "max_tokens"]:
                            if request["body"].get(field) != payload[field]:
                                raise RuntimeError(f"semantic drift: {name}/{field}")
                    samples.append({"target":name,"concurrency":concurrency,"round":round_id,"requests_per_second":24/elapsed,"upstream_connections":len({r['peer'] for r in captured}),"values":values})
        summary = []
        for concurrency in [1,8]:
            for name in targets:
                rows = [r for r in samples if r["target"]==name and r["concurrency"]==concurrency]
                values = [v for r in rows for v in r["values"]]
                summary.append({"target":name,"concurrency":concurrency,"n":len(values),"ttft_p50_ms":statistics.median(v['ttft_ms'] for v in values),"ttft_p95_ms":percentile([v['ttft_ms'] for v in values],.95),"total_p50_ms":statistics.median(v['total_ms'] for v in values),"stream_tail_p50_ms":statistics.median(v['tail_after_first_ms'] for v in values),"rps_median":statistics.median(r['requests_per_second'] for r in rows),"connections_per_batch_median":statistics.median(r['upstream_connections'] for r in rows)})
        Path(args.output).write_text(json.dumps({"scope":"loopback OpenAI-compatible SSE only; 20ms initial + 30ms tail; no paid calls","rounds":args.rounds,"summary":summary,"samples":samples},indent=2))
        print(json.dumps(summary,indent=2))
finally:
    for process in processes:
        if process.poll() is None:
            process.terminate()
            try:process.wait(timeout=10)
            except subprocess.TimeoutExpired:process.kill();process.wait()
    upstream.shutdown()
    upstream.server_close()
