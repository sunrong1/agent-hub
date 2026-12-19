"""Engineering Console V1：工程知识只读快照 + 文档完整性检查（doc_guard）。

三源（全部只读）：
  1. Vault Markdown + JSON：game:/root/repos/mybrain/20-Projects/PAOS/engineering
  2. Git 工作区：检查 source_files / tests 路径是否真实存在（dev:/opt/hub）
  3. Scheduler 注册表：校验 module.jobs 引用是否在 jobs.JOBS 内

只读红线：不写 Vault、不改代码、不改配置；检查结果最近一次快照落 kv_config，
等需要跨运行追踪问题生命周期时再考虑建表。
"""
from __future__ import annotations

import json
import logging
import shlex
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

log = logging.getLogger("hub.engineering")

CST = timezone(timedelta(hours=8))
VAULT_REL = "20-Projects/PAOS/engineering"
KV_SNAPSHOT = "engineering_doc_guard.last"
CACHE_TTL_S = 60
DEFAULT_SSH = "root@game.sunrong.site"
DEFAULT_VAULT_ROOT = "/root/repos/mybrain"
DEFAULT_CODE_ROOT = str(Path(__file__).resolve().parents[2])

SEV_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
MODULE_STATUS = ("implemented", "planned", "deprecated")
ADR_STATUS = ("accepted", "superseded", "deprecated", "proposed")
EVIDENCE_LEVELS = ("implemented_verified", "implemented_unverified", "design_only")
GRAPH_NODE_KINDS = ("module", "machine", "external", "step")
REVIEW_WINDOW_DAYS = 120

_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}


class EngineeringError(Exception):
    """Vault 不可达 / 工程知识目录缺失等不可用错误（API 映射 503）。"""

    def __init__(self, code: str, message: str = ""):
        self.code = code
        super().__init__(message or code)


# 远端一次 SSH：只读白名单目录下的 .md/.json + 当前 commit；不写任何文件。
_SNAPSHOT_PY = r'''
import json, pathlib, subprocess, sys
root = pathlib.Path(sys.argv[1]).resolve()
files = {}
errors = []
exists = root.is_dir()
if exists:
    for p in sorted(root.rglob("*")):
        try:
            if not p.is_file():
                continue
            if p.suffix.lower() not in (".md", ".json"):
                continue
            rp = p.resolve()
            rp.relative_to(root)
            if rp.stat().st_size > 200000:
                continue
            files[str(rp.relative_to(root)).replace("\\", "/")] = rp.read_text(encoding="utf-8")
        except (OSError, ValueError, UnicodeDecodeError) as e:
            errors.append({"path": str(p), "error": "%s: %s" % (type(e).__name__, e)})
commit = ""
try:
    cp = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                        capture_output=True, text=True, timeout=10)
    if cp.returncode == 0:
        commit = cp.stdout.strip()
except (OSError, subprocess.SubprocessError):
    commit = ""
print(json.dumps({"ok": True, "root": str(root), "exists": exists,
                  "commit": commit, "files": files, "errors": errors},
                 ensure_ascii=False))
'''


def _run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
    return p.returncode, p.stdout, p.stderr


def _iso(dt=None):
    return (dt or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


def clear_cache():
    """测试/手工刷新用：清空快照短缓存。"""
    _CACHE.clear()


def fetch_snapshot(opts=None, runner=None, use_cache=True):
    """单次 SSH 只读快照（允许目录白名单 + 大小上限），带 60s 短缓存。"""
    opts = opts or {}
    host = opts.get("game_ssh") or DEFAULT_SSH
    vault_root = opts.get("vault_root") or DEFAULT_VAULT_ROOT
    eng_dir = str(Path(vault_root) / VAULT_REL).replace("\\", "/")
    key = (host, eng_dir)
    ttl = float(opts.get("engineering_cache_ttl", CACHE_TTL_S))
    if use_cache and ttl > 0 and key in _CACHE:
        ts, cached = _CACHE[key]
        if time.monotonic() - ts < ttl:
            return cached
    remote = "python3 -c %s %s" % (shlex.quote(_SNAPSHOT_PY), shlex.quote(eng_dir))
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, remote]
    run = runner or opts.get("engineering_runner") or _run
    try:
        rc, out, err = run(cmd)
    except Exception as e:  # 探针异常统一转成可用性错误，由调用方映射 503
        raise EngineeringError("probe_exception", "%s: %s" % (type(e).__name__, e)) from e
    if rc != 0:
        raise EngineeringError("ssh_failed", "rc=%s %s" % (rc, (err or "")[:200]))
    lines = [ln for ln in (out or "").strip().splitlines() if ln.strip()]
    if not lines:
        raise EngineeringError("unparsable", "empty stdout")
    try:
        data = json.loads(lines[-1])
    except ValueError as e:
        raise EngineeringError("unparsable", str(e)) from e
    if not isinstance(data, dict) or not data.get("ok"):
        raise EngineeringError("probe_failed", "invalid snapshot payload")
    if use_cache and ttl > 0:
        _CACHE[key] = (time.monotonic(), data)
    return data


def _finding(rule, severity, target, message):
    return {"rule": rule, "severity": severity, "target": target, "message": message}


def _parse_md(path, text, findings):
    """解析 YAML frontmatter；失败落 finding 并返回 (None, body)。"""
    if not text.startswith("---"):
        findings.append(_finding("FRONTMATTER_INVALID", "critical", path,
                                 "缺少 YAML frontmatter"))
        return None, text
    lines = text.splitlines()
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        findings.append(_finding("FRONTMATTER_INVALID", "critical", path,
                                 "frontmatter 未闭合（缺少结尾 ---）"))
        return None, text
    body = "\n".join(lines[end + 1:]).strip()
    try:
        meta = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as e:
        findings.append(_finding("FRONTMATTER_INVALID", "critical", path,
                                 "YAML 解析失败: %s" % str(e).splitlines()[0]))
        return None, body
    if not isinstance(meta, dict):
        findings.append(_finding("FRONTMATTER_INVALID", "critical", path,
                                 "frontmatter 必须是 mapping"))
        return None, body
    return meta, body


def _str_list(value):
    return isinstance(value, list) and all(isinstance(x, str) and x.strip() for x in value)


def _path_ok(raw, repo_root):
    """只允许仓库内相对路径；绝对路径、`..`、符号链接越界全部拒绝。"""
    if not isinstance(raw, str) or not raw.strip():
        return False
    p = Path(raw.strip())
    if p.is_absolute() or ".." in p.parts:
        return False
    try:
        root = Path(repo_root).resolve()
        target = (root / p).resolve()
        target.relative_to(root)
    except (OSError, ValueError):
        return False
    return target.is_file()


def _code_links(paths, repo_cfg):
    base = str((repo_cfg or {}).get("url") or "").rstrip("/")
    branch = str((repo_cfg or {}).get("branch") or "master")
    out = []
    for p in paths:
        out.append({"path": p,
                    "url": "%s/blob/%s/%s" % (base, branch, p) if base else ""})
    return out


def _parse_date(raw):
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return datetime.strptime(raw.strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _as_str(v):
    """YAML 会把裸日期解析成 date 对象，统一转字符串用于校验/返回。"""
    if isinstance(v, str):
        return v.strip()
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return ""


def build_model(snap, *, repo_root=None, job_ids=None, now=None,
                review_window_days=REVIEW_WINDOW_DAYS):
    """把 Vault 快照解析成 Engineering Knowledge Model，并产出 findings。"""
    repo_root = str(repo_root or DEFAULT_CODE_ROOT)
    now_dt = now or datetime.now(timezone.utc)
    now_date = now_dt.date()
    files = snap.get("files") or {}
    findings = []
    if not snap.get("exists"):
        findings.append(_finding("ENGINEERING_DIR_MISSING", "critical",
                                 VAULT_REL, "Vault 中不存在工程知识目录"))
        return {"available": False, "generated_at": _iso(now_dt),
                "vault_commit": snap.get("commit") or "", "code_repo": {},
                "diagrams": [], "modules": [], "adrs": [],
                "findings": findings, "counts": {"critical": 1},
                "status": "fail"}
    for err in snap.get("errors") or []:
        findings.append(_finding("SNAPSHOT_READ_ERROR", "medium",
                                 str(err.get("path") or ""),
                                 "读取失败: %s" % (err.get("error") or "")))
    if job_ids is None:
        try:
            from hub import jobs as hub_jobs
            job_ids = {spec.id for spec in hub_jobs.JOBS}
        except Exception as e:  # 循环导入/环境异常不得阻塞解析；告警由调用方日志兜底
            log.warning("engineering: 无法加载 jobs.JOBS（job 引用检查跳过）: %s", e)
            job_ids = set()
    job_ids = set(job_ids or [])

    # ---- graph.json（先读，模块卡生成代码链接需要 code_repo 配置）
    graph_doc = None
    if "graph.json" not in files:
        findings.append(_finding("GRAPH_MISSING", "high", "graph.json",
                                 "缺少 graph.json（架构图数据）"))
    else:
        try:
            graph_doc = json.loads(files["graph.json"])
            if not isinstance(graph_doc, dict):
                raise ValueError("顶层必须是 object")
        except ValueError as e:
            findings.append(_finding("GRAPH_INVALID", "high", "graph.json",
                                     "JSON 解析失败: %s" % e))
            graph_doc = None
    code_repo = (graph_doc or {}).get("code_repo") if isinstance(graph_doc, dict) else {}
    if not isinstance(code_repo, dict):
        code_repo = {}
        if graph_doc is not None:
            findings.append(_finding("GRAPH_INVALID", "medium", "graph.json",
                                     "code_repo 必须是 object"))

    # ---- 解析模块卡
    modules = []
    adrs = []
    seen_ids = {}
    mod_files = sorted(p for p in files if p.startswith("modules/") and p.endswith(".md"))
    adr_files = sorted(p for p in files if p.startswith("adr/") and p.endswith(".md"))

    def _register_id(mid, path):
        if mid in seen_ids:
            findings.append(_finding("ID_DUPLICATE", "critical", path,
                                     "ID %s 与 %s 重复" % (mid, seen_ids[mid])))
            return False
        seen_ids[mid] = path
        return True

    for path in mod_files:
        meta, body = _parse_md(path, files[path], findings)
        if meta is None:
            continue
        mid = meta.get("id")
        if not isinstance(mid, str) or not mid.strip():
            findings.append(_finding("REQUIRED_FIELD_MISSING", "high", path,
                                     "缺少 id"))
            continue
        mid = mid.strip()
        _register_id(mid, path)
        for field in ("title", "status", "evidence_level"):
            if not isinstance(meta.get(field), str) or not meta.get(field).strip():
                findings.append(_finding("REQUIRED_FIELD_MISSING", "high", path,
                                         "缺少字段 %s" % field))
        status = str(meta.get("status") or "")
        evidence = str(meta.get("evidence_level") or "")
        if status and status not in MODULE_STATUS:
            findings.append(_finding("STATUS_INVALID", "high", path,
                                     "非法 status=%r（允许: %s）" % (status, "/".join(MODULE_STATUS))))
        if evidence and evidence not in EVIDENCE_LEVELS:
            findings.append(_finding("EVIDENCE_INVALID", "high", path,
                                     "非法 evidence_level=%r" % evidence))
        if status == "planned" and evidence == "implemented_verified":
            findings.append(_finding("PLANNED_AS_IMPLEMENTED", "medium", path,
                                     "status=planned 但 evidence_level=implemented_verified"))
        source_files = meta.get("source_files")
        tests = meta.get("tests")
        if not _str_list(source_files) or not source_files:
            findings.append(_finding("REQUIRED_FIELD_MISSING", "high", path,
                                     "source_files 必须是非空字符串列表"))
            source_files = []
        if not _str_list(tests) or not tests:
            findings.append(_finding("REQUIRED_FIELD_MISSING", "high", path,
                                     "tests 必须是非空字符串列表"))
            tests = []
        for sf in source_files:
            if not _path_ok(sf, repo_root):
                rule = "PATH_INVALID" if (Path(sf).is_absolute() or ".." in Path(sf).parts) else "SOURCE_MISSING"
                findings.append(_finding(rule, "high", path,
                                         "source_file 不存在或越界: %s" % sf))
        for tf in tests:
            if not _path_ok(tf, repo_root):
                rule = "PATH_INVALID" if (Path(tf).is_absolute() or ".." in Path(tf).parts) else "TEST_MISSING"
                findings.append(_finding(rule, "high", path,
                                         "test 不存在或越界: %s" % tf))
        jobs = meta.get("jobs") or []
        if not isinstance(jobs, list) or not all(isinstance(x, str) for x in jobs):
            findings.append(_finding("REQUIRED_FIELD_MISSING", "high", path,
                                     "jobs 必须是字符串列表"))
            jobs = []
        for j in jobs:
            if j not in job_ids:
                findings.append(_finding("JOB_REF_MISSING", "medium", path,
                                         "引用了未注册的 Job: %s" % j))
        related = meta.get("related_adrs") or []
        if not isinstance(related, list) or not all(isinstance(x, str) for x in related):
            findings.append(_finding("REQUIRED_FIELD_MISSING", "high", path,
                                     "related_adrs 必须是字符串列表"))
            related = []
        reviewed = meta.get("reviewed_at")
        reviewed_date = _parse_date(str(reviewed) if reviewed is not None else "")
        if reviewed in (None, ""):
            findings.append(_finding("REVIEW_MISSING", "low", path,
                                     "缺少 reviewed_at"))
        elif reviewed_date is None:
            findings.append(_finding("REVIEW_INVALID", "low", path,
                                     "reviewed_at 不是 YYYY-MM-DD: %r" % reviewed))
        elif (now_date - reviewed_date).days > review_window_days:
            findings.append(_finding("REVIEW_STALE", "low", path,
                                     "超过 %d 天未复核（reviewed_at=%s）"
                                     % (review_window_days, reviewed_date)))
        modules.append({
            "id": mid, "title": str(meta.get("title") or ""),
            "status": status, "evidence_level": evidence,
            "summary": str(meta.get("summary") or ""),
            "source_files": source_files, "tests": tests, "jobs": jobs,
            "related_adrs": related, "reviewed_at": str(reviewed) if reviewed else None,
            "body": body,
            "code_links": _code_links(source_files, code_repo),
            "test_links": _code_links(tests, code_repo),
        })

    # ---- 解析 ADR
    for path in adr_files:
        meta, body = _parse_md(path, files[path], findings)
        if meta is None:
            continue
        aid = meta.get("id")
        if not isinstance(aid, str) or not aid.strip():
            findings.append(_finding("REQUIRED_FIELD_MISSING", "high", path,
                                     "缺少 id"))
            continue
        aid = aid.strip()
        _register_id(aid, path)
        for field in ("title", "status", "evidence_level"):
            if not isinstance(meta.get(field), str) or not meta.get(field).strip():
                findings.append(_finding("REQUIRED_FIELD_MISSING", "high", path,
                                         "缺少字段 %s" % field))
        adr_date = _as_str(meta.get("date"))
        if not adr_date:
            findings.append(_finding("REQUIRED_FIELD_MISSING", "high", path,
                                     "缺少字段 date"))
        status = str(meta.get("status") or "")
        evidence = str(meta.get("evidence_level") or "")
        if status and status not in ADR_STATUS:
            findings.append(_finding("STATUS_INVALID", "high", path,
                                     "非法 ADR status=%r" % status))
        if evidence and evidence not in EVIDENCE_LEVELS:
            findings.append(_finding("EVIDENCE_INVALID", "high", path,
                                     "非法 evidence_level=%r" % evidence))
        if evidence in ("design_only", "implemented_unverified") and status == "accepted":
            pass  # 仅提示性字段，不强制；前端按 evidence_level 显式展示
        related_modules = meta.get("related_modules") or []
        if not isinstance(related_modules, list) or not all(isinstance(x, str) for x in related_modules):
            findings.append(_finding("REQUIRED_FIELD_MISSING", "high", path,
                                     "related_modules 必须是字符串列表"))
            related_modules = []
        evidence_refs = meta.get("evidence") or []
        if not isinstance(evidence_refs, list) or not all(isinstance(x, str) for x in evidence_refs):
            findings.append(_finding("REQUIRED_FIELD_MISSING", "high", path,
                                     "evidence 必须是字符串列表"))
            evidence_refs = []
        adrs.append({
            "id": aid, "title": str(meta.get("title") or ""),
            "status": status, "date": adr_date,
            "evidence_level": evidence,
            "related_modules": related_modules,
            "evidence": evidence_refs,
            "summary": str(meta.get("summary") or ""),
            "body": body,
        })

    module_ids = {m["id"] for m in modules}
    adr_ids = {a["id"] for a in adrs}
    for m in modules:
        for ref in m["related_adrs"]:
            if ref not in adr_ids:
                findings.append(_finding("ADR_REF_MISSING", "high",
                                         "modules/%s" % m["id"],
                                         "related_adrs 引用了不存在的 ADR: %s" % ref))
    for a in adrs:
        for ref in a["related_modules"]:
            if ref not in module_ids:
                findings.append(_finding("MODULE_REF_MISSING", "high",
                                         "adr/%s" % a["id"],
                                         "related_modules 引用了不存在的模块: %s" % ref))

    # ---- 图谱校验
    diagrams = []
    referenced_modules = set()
    if isinstance(graph_doc, dict):
        raw_diagrams = graph_doc.get("diagrams")
        if not isinstance(raw_diagrams, list) or not raw_diagrams:
            findings.append(_finding("GRAPH_INVALID", "high", "graph.json",
                                     "diagrams 必须是非空列表"))
            raw_diagrams = []
        seen_diagrams = set()
        for d in raw_diagrams:
            if not isinstance(d, dict):
                findings.append(_finding("GRAPH_INVALID", "high", "graph.json",
                                         "diagram 必须是 object"))
                continue
            did = str(d.get("id") or "").strip()
            if not did:
                findings.append(_finding("GRAPH_INVALID", "high", "graph.json",
                                         "diagram 缺少 id"))
                continue
            if did in seen_diagrams:
                findings.append(_finding("GRAPH_INVALID", "high", "graph.json",
                                         "diagram id 重复: %s" % did))
            seen_diagrams.add(did)
            nodes = d.get("nodes") if isinstance(d.get("nodes"), list) else []
            edges = d.get("edges") if isinstance(d.get("edges"), list) else []
            if not nodes:
                findings.append(_finding("GRAPH_INVALID", "medium", "graph.json:%s" % did,
                                         "diagram 没有 nodes"))
            node_ids = set()
            for n in nodes:
                if not isinstance(n, dict) or not isinstance(n.get("id"), str):
                    findings.append(_finding("GRAPH_INVALID", "high", "graph.json:%s" % did,
                                             "node 缺少 id"))
                    continue
                nid = n["id"]
                if nid in node_ids:
                    findings.append(_finding("GRAPH_INVALID", "high",
                                             "graph.json:%s" % did,
                                             "node id 重复: %s" % nid))
                node_ids.add(nid)
                kind = n.get("kind")
                if kind not in GRAPH_NODE_KINDS:
                    findings.append(_finding("GRAPH_INVALID", "medium",
                                             "graph.json:%s:%s" % (did, nid),
                                             "非法 node kind=%r" % kind))
                if kind == "module":
                    if nid not in module_ids:
                        findings.append(_finding("GRAPH_NODE_UNKNOWN", "high",
                                                 "graph.json:%s:%s" % (did, nid),
                                                 "架构图模块节点没有对应模块卡"))
                    else:
                        referenced_modules.add(nid)
                elif kind == "step":
                    ref = n.get("module")
                    if not isinstance(ref, str) or ref not in module_ids:
                        findings.append(_finding("GRAPH_NODE_UNKNOWN", "high",
                                                 "graph.json:%s:%s" % (did, nid),
                                                 "step 节点必须关联真实模块: %r" % ref))
                    else:
                        referenced_modules.add(ref)
                elif isinstance(n.get("module"), str):
                    if n["module"] not in module_ids:
                        findings.append(_finding("GRAPH_NODE_UNKNOWN", "high",
                                                 "graph.json:%s:%s" % (did, nid),
                                                 "节点关联了不存在的模块: %s" % n["module"]))
                    else:
                        referenced_modules.add(n["module"])
            for e in edges:
                if not isinstance(e, dict) or e.get("from") not in node_ids or e.get("to") not in node_ids:
                    findings.append(_finding("GRAPH_EDGE_UNKNOWN", "high",
                                             "graph.json:%s" % did,
                                             "edge 端点不存在: %r" % (e,)))
            diagrams.append({
                "id": did, "title": str(d.get("title") or did),
                "question": str(d.get("question") or ""),
                "width": int(d.get("width") or 1200),
                "height": int(d.get("height") or 720),
                "lanes": d.get("lanes") or [],
                "nodes": nodes, "edges": edges,
            })
    for mid in sorted(module_ids - referenced_modules):
        findings.append(_finding("MODULE_NOT_IN_GRAPH", "medium", "graph.json",
                                 "模块卡未出现在任何架构图节点中: %s" % mid))

    findings.sort(key=lambda f: (SEV_ORDER.get(f["severity"], 9), f["rule"], f["target"]))
    counts = {}
    for f in findings:
        counts[f["severity"]] = counts.get(f["severity"], 0) + 1
    if counts.get("critical") or counts.get("high"):
        overall = "fail"
    elif counts.get("medium") or counts.get("low"):
        overall = "warn"
    else:
        overall = "ok"

    return {
        "available": True,
        "generated_at": _iso(now_dt),
        "vault_commit": snap.get("commit") or "",
        "code_repo": code_repo,
        "diagrams": diagrams,
        "modules": sorted(modules, key=lambda m: m["id"]),
        "adrs": sorted(adrs, key=lambda a: a["id"]),
        "findings": findings,
        "counts": counts,
        "status": overall,
    }


def load_model(opts=None, runner=None, use_cache=True, repo_root=None,
               job_ids=None, now=None):
    opts = opts or {}
    snap = fetch_snapshot(opts, runner=runner, use_cache=use_cache)
    return build_model(snap, repo_root=repo_root or opts.get("code_root") or DEFAULT_CODE_ROOT,
                       job_ids=job_ids, now=now)


def api_graph(opts=None, runner=None):
    m = load_model(opts, runner=runner)
    if not m["available"]:
        raise EngineeringError("engineering_dir_missing",
                               "Vault 缺少 %s" % VAULT_REL)
    return {"generated_at": m["generated_at"], "vault_commit": m["vault_commit"],
            "code_repo": m["code_repo"], "diagrams": m["diagrams"]}


def api_modules(opts=None, runner=None):
    m = load_model(opts, runner=runner)
    if not m["available"]:
        raise EngineeringError("engineering_dir_missing",
                               "Vault 缺少 %s" % VAULT_REL)
    return {"generated_at": m["generated_at"], "vault_commit": m["vault_commit"],
            "code_repo": m["code_repo"],
            "modules": m["modules"], "adrs": m["adrs"]}


def run_checks(opts=None, runner=None, now=None, repo_root=None, job_ids=None):
    """doc_guard 核心：fresh snapshot → 校验 → 返回快照结果（不写库）。"""
    m = load_model(opts, runner=runner, use_cache=False, repo_root=repo_root,
                   job_ids=job_ids, now=now)
    return {
        "generated_at": m["generated_at"],
        "vault_commit": m["vault_commit"],
        "status": m["status"],
        "counts": m["counts"],
        "findings": m["findings"],
        "checked": {"modules": len(m["modules"]), "adrs": len(m["adrs"]),
                    "diagrams": len(m["diagrams"])},
    }


def store_snapshot(conn, result, now=None):
    """最近一次 doc_guard 快照落 kv_config（单 key；不建表）。"""
    ts = _iso(now)
    conn.execute(
        "INSERT OR REPLACE INTO kv_config(key, value, updated_at) VALUES(?,?,?)",
        (KV_SNAPSHOT, json.dumps(result, ensure_ascii=False), ts))
    conn.commit()
    return {"ok": True, "key": KV_SNAPSHOT, "updated_at": ts}


def latest(conn):
    """读取最近一次 doc_guard 快照；未运行/损坏时返回 unknown 且不抛错。"""
    row = conn.execute(
        "SELECT value, updated_at FROM kv_config WHERE key=?", (KV_SNAPSHOT,)).fetchone()
    if row is None:
        return {"status": "unknown", "note": "doc_guard 尚未运行",
                "findings": [], "counts": {}, "generated_at": None,
                "updated_at": None, "vault_commit": "", "checked": {}}
    try:
        data = json.loads(row[0])
        if not isinstance(data, dict):
            raise ValueError("snapshot must be object")
    except (TypeError, ValueError) as e:
        log.warning("engineering: doc_guard 快照损坏，按 unknown 返回: %s", e)
        return {"status": "unknown", "note": "doc_guard 快照损坏: %s" % e,
                "findings": [], "counts": {}, "generated_at": None,
                "updated_at": row[1], "vault_commit": "", "checked": {}}
    data["updated_at"] = row[1]
    return data
