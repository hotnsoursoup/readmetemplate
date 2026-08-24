#!/usr/bin/env python3
from __future__ import annotations

import json
import math
import os
import signal
import statistics
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".bifrost-spike"
APP_DIR = WORK / "app"
ART = ROOT / "bifrost-spike-artifacts"
LOG = ART / "bifrost.log"
RESULT = ART / "result.json"
FAKE_PORT = 18080
GW_PORT = 18081
VERSION = "v1.6.11"
PROVIDER_KEY = "sk-spike-secret-not-real"
PRIVATE_MARKER = "SPIKE_PRIVATE_PROMPT_5E7A_DO_NOT_PERSIST"
HEADERS = {
    "x-spike-invocation-id": "inv-001",
    "x-spike-workload": "employee-concierge",
    "x-spike-business-id": "business-001",
    "x-spike-location-id": "location-001",
}
STATE: dict[str, Any] = {"lock": threading.Lock(), "requests": [], "responses": 0, "forced_500": 0}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def send_json(self, status: int, obj: dict[str, Any]) -> None:
        b = json.dumps(obj, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.endswith("/models"):
            self.send_json(200, {"object": "list", "data": [{"id": "gpt-4o-mini", "object": "model", "created": 1, "owned_by": "spike"}]})
        else:
            self.send_json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:  # noqa: N802
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        body = json.loads(raw or b"{}")
        rec = {"path": self.path, "authorization": self.headers.get("Authorization"), "body": body}
        with STATE["lock"]:
            STATE["requests"].append(rec)
        if not self.path.endswith("/responses"):
            self.send_json(404, {"error": {"message": "not found"}})
            return
        with STATE["lock"]:
            STATE["responses"] += 1
        if "SPIKE_FORCE_500" in json.dumps(body):
            with STATE["lock"]:
                STATE["forced_500"] += 1
            self.send_json(500, {"error": {"message": "forced", "type": "server_error"}})
            return
        if body.get("model") != "gpt-4o-mini":
            self.send_json(404, {"error": {"message": "unknown model", "type": "invalid_request_error"}})
            return
        text = json.dumps({"answer": "ok", "suggested_guidance_id": None, "mutation_claim": False}, separators=(",", ":"))
        self.send_json(200, {
            "id": "resp_spike_1", "object": "response", "created_at": int(time.time()), "status": "completed",
            "error": None, "incomplete_details": None, "instructions": None, "max_output_tokens": 128,
            "model": "gpt-4o-mini",
            "output": [{"id": "msg_spike_1", "type": "message", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": text, "annotations": [], "logprobs": []}]}],
            "parallel_tool_calls": False, "previous_response_id": None,
            "reasoning": {"effort": None, "summary": None}, "store": False, "temperature": 0,
            "text": {"format": {"type": "text"}}, "tool_choice": "auto", "tools": [], "top_p": 1,
            "truncation": "disabled", "metadata": {},
            "usage": {"input_tokens": 11, "input_tokens_details": {"cached_tokens": 0},
                      "output_tokens": 7, "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 18},
        })


def request(method: str, url: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None, timeout: float = 10) -> tuple[int, Any, float]:
    data = json.dumps(body).encode() if body is not None else None
    h = {"Accept": "application/json"}
    if body is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    ms = (time.perf_counter() - start) * 1000
    try:
        payload = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        payload = raw.decode(errors="replace")
    return status, payload, ms


def payload(model: str = "openai/gpt-4o-mini", text: str = PRIVATE_MARKER) -> dict[str, Any]:
    return {
        "model": model,
        "input": [{"role": "user", "content": [{"type": "input_text", "text": text}]}],
        "store": False, "max_output_tokens": 128, "temperature": 0,
        "parallel_tool_calls": False, "tools": [],
        "text": {"format": {"type": "json_schema", "name": "proposal", "strict": True,
                            "schema": {"type": "object", "properties": {"answer": {"type": "string"},
                            "suggested_guidance_id": {"type": ["string", "null"]}, "mutation_claim": {"type": "boolean"}},
                            "required": ["answer", "suggested_guidance_id", "mutation_claim"], "additionalProperties": False}}},
    }


def write_config() -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    cfg = {
        "providers": {"openai": {"keys": [{"name": "spike", "value": "env.OPENAI_API_KEY", "models": ["gpt-4o-mini"], "weight": 1.0}],
            "network_config": {"base_url": f"http://127.0.0.1:{FAKE_PORT}/v1", "allow_private_network": True,
                               "default_request_timeout_in_seconds": 10, "max_retries": 0}}},
        "client": {"initial_pool_size": 16, "enable_logging": True, "disable_content_logging": True,
                   "retain_content_in_object_storage": False, "allow_per_request_content_storage_override": False,
                   "log_retention_days": 1, "logging_headers": sorted(HEADERS), "required_headers": sorted(HEADERS),
                   "enforce_auth_on_inference": False, "allow_direct_keys": False,
                   "header_filter_config": {"allowlist": [], "denylist": []},
                   "compat": {"should_drop_params": False, "should_convert_params": False},
                   "mcp_tool_sync_interval": 0, "mcp_disable_auto_tool_inject": True},
    }
    (APP_DIR / "config.json").write_text(json.dumps(cfg, indent=2))


def wait_ready(proc: subprocess.Popen[str]) -> None:
    end = time.monotonic() + 150
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise RuntimeError(f"Bifrost exited early: {proc.returncode}")
        try:
            if request("GET", f"http://127.0.0.1:{GW_PORT}/health", timeout=2)[0] == 200:
                return
        except Exception:
            pass
        time.sleep(.5)
    raise RuntimeError("Bifrost readiness timeout")


def pct(vals: list[float], p: float) -> float:
    vals = sorted(vals)
    return vals[max(0, min(len(vals)-1, math.ceil(len(vals)*p)-1))]


def scan(root: Path, marker: str) -> list[str]:
    needle = marker.encode()
    hits = []
    if not root.exists():
        return hits
    for p in root.rglob("*"):
        if p.is_file():
            try:
                if needle in p.read_bytes():
                    hits.append(str(p.relative_to(ROOT)))
            except OSError:
                pass
    return hits


def main() -> int:
    ART.mkdir(exist_ok=True)
    write_config()
    checks: list[dict[str, Any]] = []
    def ck(name: str, ok: bool, detail: Any) -> None:
        checks.append({"name": name, "passed": bool(ok), "detail": detail})

    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), Fake)
    t = threading.Thread(target=fake.serve_forever, daemon=True); t.start()
    log = LOG.open("w")
    proc: subprocess.Popen[str] | None = None
    try:
        env = os.environ.copy(); env["OPENAI_API_KEY"] = PROVIDER_KEY
        cmd = ["npx", "-y", "@maximhq/bifrost", "--transport-version", VERSION,
               "-app-dir", str(APP_DIR), "-host", "127.0.0.1", "-port", str(GW_PORT),
               "-log-style", "json", "-log-level", "debug"]
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, text=True)
        wait_ready(proc); ck("gateway_ready", True, VERSION)

        # Direct control.
        s, _, direct0 = request("POST", f"http://127.0.0.1:{FAKE_PORT}/v1/responses",
                                payload(model="gpt-4o-mini"), {"Authorization": f"Bearer {PROVIDER_KEY}"})
        ck("direct_control", s == 200, {"status": s, "ms": round(direct0,3)})

        with STATE["lock"]: before = STATE["responses"]
        s, b, _ = request("POST", f"http://127.0.0.1:{GW_PORT}/v1/responses", payload())
        with STATE["lock"]: after = STATE["responses"]
        ck("missing_headers_rejected_pre_provider", s == 400 and after == before, {"status": s, "upstream_delta": after-before, "body": b})

        s, out, gw0 = request("POST", f"http://127.0.0.1:{GW_PORT}/v1/responses", payload(), HEADERS)
        ck("responses_success", s == 200 and isinstance(out, dict), {"status": s, "ms": round(gw0,3), "body": out})
        with STATE["lock"]:
            records = [r for r in STATE["requests"] if r["path"].endswith("/responses")]
        rec = records[-1]; up = rec["body"]
        ck("model_normalized", up.get("model") == "gpt-4o-mini", up.get("model"))
        ck("store_false_preserved", up.get("store") is False, up.get("store"))
        ck("no_tools", up.get("tools") in ([], None), up.get("tools"))
        fmt = ((up.get("text") or {}).get("format") or {})
        ck("strict_schema_preserved", fmt.get("type") == "json_schema" and fmt.get("strict") is True, fmt)
        ck("provider_secret_only_upstream", rec.get("authorization") == f"Bearer {PROVIDER_KEY}", bool(rec.get("authorization")))
        usage = out.get("usage") if isinstance(out, dict) else None
        ck("usage_round_trip", isinstance(usage, dict) and usage.get("total_tokens") == 18, usage)

        with STATE["lock"]: before = STATE["responses"]
        s, b, _ = request("POST", f"http://127.0.0.1:{GW_PORT}/v1/responses", payload(model="openai/gpt-4o"), HEADERS)
        with STATE["lock"]: after = STATE["responses"]
        ck("unconfigured_model_blocked_pre_provider", s >= 400 and after == before, {"status": s, "upstream_delta": after-before, "body": b})

        with STATE["lock"]: before = STATE["forced_500"]
        s, b, _ = request("POST", f"http://127.0.0.1:{GW_PORT}/v1/responses", payload(text="SPIKE_FORCE_500"), HEADERS)
        with STATE["lock"]: after = STATE["forced_500"]
        ck("no_hidden_retry", s >= 500 and after-before == 1, {"status": s, "attempts": after-before, "body": b})

        ds, gs = [], []
        for i in range(12):
            p = payload(text=f"SPIKE_LATENCY_{i}")
            s, _, ms = request("POST", f"http://127.0.0.1:{FAKE_PORT}/v1/responses", {**p, "model": "gpt-4o-mini"}, {"Authorization": f"Bearer {PROVIDER_KEY}"})
            if s == 200: ds.append(ms)
            s, _, ms = request("POST", f"http://127.0.0.1:{GW_PORT}/v1/responses", p, HEADERS)
            if s == 200: gs.append(ms)
        lat = {"n": min(len(ds),len(gs)), "direct_median_ms": round(statistics.median(ds),3) if ds else None,
               "direct_p95_ms": round(pct(ds,.95),3) if ds else None,
               "gateway_median_ms": round(statistics.median(gs),3) if gs else None,
               "gateway_p95_ms": round(pct(gs,.95),3) if gs else None}
        if ds and gs: lat["median_proxy_overhead_ms"] = round(statistics.median(gs)-statistics.median(ds),3)
        ck("latency_sample_complete", len(ds)==12 and len(gs)==12, lat)
    except Exception as e:
        ck("harness_exception", False, {"type": type(e).__name__, "message": str(e)})
    finally:
        if proc and proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try: proc.wait(timeout=20)
            except subprocess.TimeoutExpired: proc.kill(); proc.wait(timeout=5)
        log.close(); fake.shutdown(); fake.server_close(); t.join(timeout=2)

    ck("prompt_not_persisted", not scan(APP_DIR, PRIVATE_MARKER), scan(APP_DIR, PRIVATE_MARKER))
    secret_hits = scan(APP_DIR, PROVIDER_KEY)
    log_text = LOG.read_text(errors="replace") if LOG.exists() else ""
    ck("provider_secret_not_persisted_or_logged", not secret_hits and PROVIDER_KEY not in log_text,
       {"app_hits": secret_hits, "stdout_has_secret": PROVIDER_KEY in log_text})

    result = {"schema":1, "bifrost_version":VERSION, "scope":"generic isolated gateway runtime spike",
              "checks":checks, "passed":all(c["passed"] for c in checks),
              "failed":[c["name"] for c in checks if not c["passed"]]}
    RESULT.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1

if __name__ == "__main__":
    raise SystemExit(main())
