#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / ".bifrost-governance-spike"
ART = ROOT / "bifrost-governance-artifacts"
LOG = ART / "bifrost.log"
RESULT = ART / "result.json"
FAKE_PORT = 18180
GW_PORT = 18181
VERSION = "v1.6.11"
PROVIDER_KEY = "sk-governance-provider-secret-not-real"
MARKER = "GOVERNANCE_PRIVATE_PROMPT_F0A4_DO_NOT_PERSIST"
ATTR = {
    "x-spike-invocation-id": "inv-governance-001",
    "x-spike-workload": "employee-concierge",
    "x-spike-business-id": "business-001",
    "x-spike-location-id": "location-001",
}
STATE: dict[str, Any] = {"lock": threading.Lock(), "responses": 0}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def send_json(self, status: int, obj: dict[str, Any]) -> None:
        data = json.dumps(obj, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.endswith("/models"):
            self.send_json(200, {"object":"list","data":[{"id":"gpt-4o-mini","object":"model","created":1,"owned_by":"spike"}]})
        else:
            self.send_json(404, {"error":{"message":"not found"}})

    def do_POST(self) -> None:  # noqa: N802
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        body = json.loads(raw or b"{}")
        if not self.path.endswith("/responses"):
            self.send_json(404, {"error":{"message":"not found"}})
            return
        with STATE["lock"]:
            STATE["responses"] += 1
        text = json.dumps({"answer":"ok","suggested_guidance_id":None,"mutation_claim":False}, separators=(",", ":"))
        self.send_json(200, {
            "id":"resp_gov_1","object":"response","created_at":int(time.time()),"status":"completed",
            "error":None,"incomplete_details":None,"instructions":None,"max_output_tokens":128,
            "model":"gpt-4o-mini","output":[{"id":"msg_gov_1","type":"message","status":"completed","role":"assistant",
            "content":[{"type":"output_text","text":text,"annotations":[],"logprobs":[]}]}],
            "parallel_tool_calls":False,"previous_response_id":None,"reasoning":{"effort":None,"summary":None},
            "store":False,"temperature":0,"text":{"format":{"type":"text"}},"tool_choice":"auto","tools":[],
            "top_p":1,"truncation":"disabled","metadata":{},
            "usage":{"input_tokens":11,"input_tokens_details":{"cached_tokens":0},"output_tokens":7,
            "output_tokens_details":{"reasoning_tokens":0},"total_tokens":18}
        })


def http(method: str, path: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None, timeout: float = 10) -> tuple[int, Any]:
    data = None if body is None else json.dumps(body).encode()
    h = {"Accept":"application/json"}
    if body is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    req = urllib.request.Request(f"http://127.0.0.1:{GW_PORT}{path}", data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    try:
        return status, json.loads(raw or b"{}")
    except json.JSONDecodeError:
        return status, raw.decode(errors="replace")


def provider_payload(text: str = MARKER, model: str = "openai/gpt-4o-mini") -> dict[str, Any]:
    return {
        "model": model,
        "input":[{"role":"user","content":[{"type":"input_text","text":text}]}],
        "store":False,"max_output_tokens":128,"temperature":0,"parallel_tool_calls":False,"tools":[],
        "text":{"format":{"type":"json_schema","name":"proposal","strict":True,"schema":{"type":"object",
        "properties":{"answer":{"type":"string"},"suggested_guidance_id":{"type":["string","null"]},
        "mutation_claim":{"type":"boolean"}},"required":["answer","suggested_guidance_id","mutation_claim"],
        "additionalProperties":False}}}
    }


def recursive_vk(obj: Any) -> str | None:
    if isinstance(obj, str) and obj.startswith("sk-bf-"):
        return obj
    if isinstance(obj, dict):
        for v in obj.values():
            found = recursive_vk(v)
            if found:
                return found
    if isinstance(obj, list):
        for v in obj:
            found = recursive_vk(v)
            if found:
                return found
    return None


def write_config() -> None:
    APP.mkdir(parents=True, exist_ok=True)
    cfg = {
        "$schema":"https://www.getbifrost.ai/schema",
        "providers":{"openai":{"keys":[{"name":"spike","value":"env.OPENAI_API_KEY","models":["gpt-4o-mini"],"weight":1.0}],
        "network_config":{"base_url":f"http://127.0.0.1:{FAKE_PORT}/v1","allow_private_network":True,
        "default_request_timeout_in_seconds":10,"max_retries":0}}},
        "client":{"initial_pool_size":16,"enable_logging":True,"disable_content_logging":True,
        "retain_content_in_object_storage":False,"allow_per_request_content_storage_override":False,
        "log_retention_days":1,"logging_headers":sorted(ATTR),"required_headers":sorted(ATTR),
        "enforce_auth_on_inference":True,"allow_direct_keys":False,
        "header_filter_config":{"allowlist":[],"denylist":[]},"mcp_tool_sync_interval":0,"mcp_disable_auto_tool_inject":True}
    }
    (APP/"config.json").write_text(json.dumps(cfg, indent=2))


def wait_ready(proc: subprocess.Popen[str]) -> None:
    deadline = time.monotonic()+150
    while time.monotonic()<deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Bifrost exited early: {proc.returncode}")
        try:
            if http("GET","/health",timeout=2)[0] == 200:
                return
        except Exception:
            pass
        time.sleep(.5)
    raise RuntimeError("readiness timeout")


def log_db_summary() -> dict[str, Any]:
    db = APP/"logs.db"
    if not db.exists():
        return {"exists":False}
    con = sqlite3.connect(db)
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        if "logs" not in tables:
            return {"exists":True,"tables":tables,"logs_table":False}
        cols = [r[1] for r in con.execute("PRAGMA table_info(logs)")]
        wanted = [c for c in ["id","provider","model","status","prompt_tokens","completion_tokens","total_tokens","cost","raw_request","raw_response","responses_input_history","responses_output","virtual_key_id","virtual_key_name"] if c in cols]
        rows = con.execute(f"SELECT {','.join(wanted)} FROM logs ORDER BY timestamp DESC LIMIT 8").fetchall()
        out = [dict(zip(wanted,row)) for row in rows]
        return {"exists":True,"logs_table":True,"columns":wanted,"rows":out}
    finally:
        con.close()


def scan(marker: str) -> list[str]:
    needle=marker.encode(); hits=[]
    for p in APP.rglob("*"):
        if p.is_file():
            try:
                if needle in p.read_bytes(): hits.append(str(p.relative_to(ROOT)))
            except OSError: pass
    return hits


def main() -> int:
    ART.mkdir(exist_ok=True); write_config(); checks=[]
    def ck(name: str, ok: bool, detail: Any) -> None: checks.append({"name":name,"passed":bool(ok),"detail":detail})
    fake=ThreadingHTTPServer(("127.0.0.1",FAKE_PORT),Fake); thread=threading.Thread(target=fake.serve_forever,daemon=True); thread.start()
    log=LOG.open("w"); proc=None
    try:
        env=os.environ.copy(); env["OPENAI_API_KEY"]=PROVIDER_KEY
        proc=subprocess.Popen(["npx","-y","@maximhq/bifrost","--transport-version",VERSION,"-app-dir",str(APP),
            "-host","127.0.0.1","-port",str(GW_PORT),"-log-style","json","-log-level","info"],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT,text=True)
        wait_ready(proc); ck("gateway_ready",True,VERSION)

        with STATE["lock"]: before=STATE["responses"]
        s,b=http("POST","/v1/responses",provider_payload(),ATTR)
        with STATE["lock"]: after=STATE["responses"]
        ck("auth_required_without_virtual_key",s==401 and after==before,{"status":s,"upstream_delta":after-before,"body":b})

        create={"name":"spike-concierge","description":"temporary governance spike","provider_configs":[{"provider":"openai","weight":1.0,"allowed_models":["gpt-4o-mini"],"key_ids":["*"]}],"is_active":True}
        s,b=http("POST","/api/governance/virtual-keys",create)
        vk=recursive_vk(b)
        ck("virtual_key_created",s in (200,201) and bool(vk),{"status":s,"value_found":bool(vk),"body":b})
        if not vk: raise RuntimeError("virtual key value missing from create response")
        auth={**ATTR,"x-bf-vk":vk}

        with STATE["lock"]: before=STATE["responses"]
        s,b=http("POST","/v1/responses",provider_payload(),auth)
        with STATE["lock"]: after=STATE["responses"]
        ck("virtual_key_allows_scoped_model",s==200 and after-before==1,{"status":s,"upstream_delta":after-before,"usage":b.get("usage") if isinstance(b,dict) else None})

        with STATE["lock"]: before=STATE["responses"]
        s,b=http("POST","/v1/responses",provider_payload(model="openai/gpt-4o"),auth)
        with STATE["lock"]: after=STATE["responses"]
        ck("virtual_key_blocks_unallowed_model",s>=400 and after==before,{"status":s,"upstream_delta":after-before,"body":b})

        with STATE["lock"]: before=STATE["responses"]
        s,b=http("POST","/v1/responses",provider_payload(),{**ATTR,"x-bf-vk":"sk-bf-invalid-spike"})
        with STATE["lock"]: after=STATE["responses"]
        ck("invalid_virtual_key_rejected_pre_provider",s==401 and after==before,{"status":s,"upstream_delta":after-before,"body":b})

        limited={"name":"spike-rate-limited","provider_configs":[{"provider":"openai","weight":1.0,"allowed_models":["gpt-4o-mini"],"key_ids":["*"]}],
                 "rate_limit":{"request_max_limit":1,"request_reset_duration":"1m","token_max_limit":100000,"token_reset_duration":"1m"},"is_active":True}
        s,b=http("POST","/api/governance/virtual-keys",limited); limited_vk=recursive_vk(b)
        ck("rate_limited_virtual_key_created",s in (200,201) and bool(limited_vk),{"status":s,"value_found":bool(limited_vk)})
        if limited_vk:
            lh={**ATTR,"x-bf-vk":limited_vk}
            with STATE["lock"]: before=STATE["responses"]
            s1,b1=http("POST","/v1/responses",provider_payload(text="RATE_FIRST"),lh)
            s2,b2=http("POST","/v1/responses",provider_payload(text="RATE_SECOND"),lh)
            with STATE["lock"]: after=STATE["responses"]
            ck("single_replica_request_rate_limit_enforced",s1==200 and s2==429 and after-before==1,
               {"first":s1,"second":s2,"upstream_delta":after-before,"second_body":b2})
    except Exception as e:
        ck("harness_exception",False,{"type":type(e).__name__,"message":str(e)})
    finally:
        if proc and proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try: proc.wait(timeout=20)
            except subprocess.TimeoutExpired: proc.kill(); proc.wait(timeout=5)
        log.close(); fake.shutdown(); fake.server_close(); thread.join(timeout=2)

    db=log_db_summary(); (ART/"log-db-summary.json").write_text(json.dumps(db,indent=2,default=str))
    rows=db.get("rows",[]) if isinstance(db,dict) else []
    usage_rows=[r for r in rows if r.get("total_tokens") == 18]
    content_fields=("raw_request","raw_response","responses_input_history","responses_output")
    content_empty=all(not r.get(c) for r in rows for c in content_fields if c in r)
    ck("log_db_keeps_usage_metadata",bool(usage_rows),{"matching_rows":len(usage_rows),"sample":usage_rows[:2]})
    ck("log_db_content_fields_empty_when_disabled",bool(rows) and content_empty,{"row_count":len(rows),"content_columns":[c for c in content_fields if rows and c in rows[0]]})
    ck("private_prompt_not_persisted",not scan(MARKER),scan(MARKER))
    secret_hits=scan(PROVIDER_KEY); text=LOG.read_text(errors="replace")
    ck("provider_secret_not_persisted_or_logged",not secret_hits and PROVIDER_KEY not in text,{"app_hits":secret_hits,"stdout":PROVIDER_KEY in text})

    result={"schema":1,"bifrost_version":VERSION,"scope":"generic virtual-key/logging governance spike","checks":checks,
            "passed":all(c["passed"] for c in checks),"failed":[c["name"] for c in checks if not c["passed"]]}
    RESULT.write_text(json.dumps(result,indent=2,default=str)); print(json.dumps(result,indent=2,default=str))
    return 0 if result["passed"] else 1

if __name__ == "__main__": raise SystemExit(main())
