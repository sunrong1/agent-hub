import json
import os
import shlex
import tempfile
import uuid
from typing import Optional

import yaml

from . import AgentResult, _exec


def read_default_model(config_path: str) -> Optional[str]:
    try:
        with open(config_path, encoding="utf-8") as f:
            d = yaml.safe_load(f)
        return (d.get("model") or {}).get("default")
    except (OSError, yaml.YAMLError, AttributeError):
        return None


class HermesAdapter:
    name = "hermes"

    def __init__(self, cli_path: str = "hermes", default_model: Optional[str] = None,
                 ssh_host: Optional[str] = None, name: Optional[str] = None,
                 hermes_home: Optional[str] = None, model: Optional[str] = None,
                 provider: Optional[str] = None):
        self.cli_path = cli_path
        self.default_model = default_model
        self.ssh_host = ssh_host
        self.hermes_home = hermes_home
        self.model = model
        self.provider = provider
        if name:
            self.name = name

    async def run(self, task: str, *, model: Optional[str] = None,
                  timeout_s: int = 180, session: Optional[str] = None,
                  toolsets: Optional[list] = None) -> AgentResult:
        """toolsets：只启用指定 toolset（`-t a,b`）。

        12-18 实测：`-t hub` 只保留 hub 的 MCP 工具 + tool_search/tool_describe/
        tool_call，terminal / execute_code / file / web / browser / skills 全部物理
        消失，MCP 调用链路正常。用于把「生成计划」这类纯结构化任务与环境探索隔离。
        None = 不传 -t，保持既有行为。
        """
        fd, usage_local = tempfile.mkstemp(prefix="hub-usage-", suffix=".json")
        os.close(fd)
        usage_path = usage_local if not self.ssh_host else f"/tmp/hub-usage-{uuid.uuid4().hex}.json"
        cmd = [self.cli_path, "-z", task, "--cli", "--usage-file", usage_path]
        if toolsets:
            names = toolsets if isinstance(toolsets, (list, tuple)) else [toolsets]
            cmd += ["-t", ",".join(str(x) for x in names)]
        eff_model = model or self.model
        eff_provider = self.provider
        if eff_model:
            cmd += ["-m", eff_model]
        if eff_provider:
            cmd += ["--provider", eff_provider]
        if self.ssh_host:
            # 跨机调用：整条命令作为一个参数传给远端 shell，避免拆词
            remote = shlex.join(cmd)
            if self.hermes_home:
                remote = f"HERMES_HOME={shlex.quote(self.hermes_home)} " + remote
            cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                   self.ssh_host, remote]
        elif self.hermes_home:
            cmd = ["env", f"HERMES_HOME={self.hermes_home}"] + cmd
        marker = uuid.uuid4().hex
        out, err, ms, st = await _exec(cmd, timeout_s + (15 if self.ssh_host else 0),
                                       marker=marker)
        prompt_tokens = completion_tokens = None
        used_model = eff_model or self.default_model
        usage_json = None
        try:
            if self.ssh_host:
                u_out, _, _, u_st = await _exec(
                    ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", self.ssh_host,
                     f"cat {shlex.quote(usage_path)} 2>/dev/null; rm -f {shlex.quote(usage_path)}"], 20)
                usage_json = u_out if u_st == "ok" else None
            else:
                with open(usage_local, encoding="utf-8") as f:
                    usage_json = f.read()
        except OSError:
            usage_json = None
        finally:
            try:
                os.unlink(usage_local)
            except OSError:
                pass
        if usage_json:
            try:
                ud = json.loads(usage_json)
                prompt_tokens = ud.get("input_tokens")
                completion_tokens = ud.get("output_tokens")
                used_model = ud.get("model") or used_model
            except (json.JSONDecodeError, AttributeError):
                pass
        if st != "ok":
            return AgentResult(status=st, latency_ms=ms, raw=(err or out or "")[-500:],
                               prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                               model=used_model)
        return AgentResult(status="ok", answer=out.strip(), latency_ms=ms,
                           model=used_model, prompt_tokens=prompt_tokens,
                           completion_tokens=completion_tokens, raw=out[-2000:])
