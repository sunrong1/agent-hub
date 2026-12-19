"""L0 宪法层：把「约定」变成「结构断言」。

这些测试不测业务行为，测的是**架构不变量**——EGP §4 八条与 §5 SSOT 里
那些过去只能靠 code review 自觉的规则，在这里变成红灯。

覆盖：
  A1 每个 MCP 工具都必须在 admission.CAPABILITIES 登记（漏登记 = 权限洞）
  A2 CAPABILITIES 不许有幽灵条目（声明了但没实现）
  A3 每个 MCP 工具都必须真的调用 admit_tool（不许绕过准入链）
  A4 声明 content_checked 的能力，其下游模块必须真的调用了 verifier.verify
  A5 准入链顺序在源码层面固定：admit() 内 identity 必须先于 capability
"""
import ast
import inspect
import pathlib

from hub import admission, capability

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "hub"


def _parse(name):
    return ast.parse((SRC / name).read_text(encoding="utf-8"))


def _mcp_tool_funcs():
    """mcp_face.py 里所有 @mcp.tool() 装饰的函数：{name: FunctionDef}。"""
    tools = {}
    for node in ast.walk(_parse("mcp_face.py")):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if (isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr == "tool"):
                tools[node.name] = node
    return tools


def _calls_admit_tool(fn) -> bool:
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            f = node.func
            if (isinstance(f, ast.Attribute)
                    and f.attr == "admit_tool"
                    and isinstance(f.value, ast.Name)
                    and f.value.id == "admission"):
                return True
    return False


def test_a1_every_mcp_tool_is_registered():
    """A1：每个 MCP 工具都要在能力注册表登记。"""
    tools = set(_mcp_tool_funcs())
    registered = set(admission.CAPABILITIES)
    missing = tools - registered
    assert not missing, (
        "以下 MCP 工具未在 admission.CAPABILITIES 登记，等于绕过准入声明：%s\n"
        "修法：在 CAPABILITIES 里补一条 Spec(target=..., access=...)，"
        "并在工具里改用 admission.admit_tool()。" % sorted(missing))


def test_a2_no_ghost_capabilities():
    """A2：注册表里不许有已声明但未实现的幽灵条目（防止重命名后残留）。"""
    ghosts = set(admission.CAPABILITIES) - set(_mcp_tool_funcs())
    assert not ghosts, (
        "以下能力已声明但 mcp_face 里没有对应工具，属陈旧声明：%s" % sorted(ghosts))


def test_a3_every_mcp_tool_calls_admission():
    """A3：每个工具都必须真的调用 admit_tool，不许只声明不执行。"""
    offenders = [n for n, fn in _mcp_tool_funcs().items() if not _calls_admit_tool(fn)]
    assert not offenders, (
        "以下工具没有调用 admission.admit_tool()，门禁可被绕过：%s" % sorted(offenders))


def test_a4_content_checked_capabilities_really_verify():
    """A4：声明 content_checked 的能力，其下游模块必须真的调 verifier.verify。

    防止「声明了过内容门禁、实际没调」——那比没声明更危险，因为它骗过审计。
    """
    # 能力名 -> 承载实现的模块文件
    impl = {"vault_write": "vault.py", "blog_write": "blog.py"}

    for cap_name, spec in admission.CAPABILITIES.items():
        if not spec.content_checked:
            continue
        assert cap_name in impl, (
            "能力 %s 声明了 content_checked，但测试未指定其实现模块，请补 impl 映射" % cap_name)
        tree = _parse(impl[cap_name])
        found = any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "verify"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "verifier"
            for node in ast.walk(tree))
        assert found, (
            "%s 声明 content_checked=True，但 %s 里找不到 verifier.verify 调用"
            % (cap_name, impl[cap_name]))


def test_a5_admission_chain_order_is_identity_then_capability():
    """A5：准入链顺序必须是 identity → capability，源码层面锁死。

    顺序颠倒会让「未授权身份」先拿到 capability 判定结果，泄漏授权配置。
    """
    tree = _parse("admission.py")
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "admit"), None)
    assert fn is not None, "admission.admit() 不存在"

    seq = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if attr in ("gate_write", "gate_read"):
                seq.append((node.lineno, "identity"))
            elif attr == "check":
                seq.append((node.lineno, "capability"))
    seq.sort()
    layers = [layer for _, layer in seq]
    # gate_write 与 gate_read 写在同一个三元表达式里，AST 会连续产出两个 identity，
    # 这里只消除相邻重复，保留层的相对顺序。
    dedup = []
    for layer in layers:
        if not dedup or dedup[-1] != layer:
            dedup.append(layer)
    assert dedup[:2] == ["identity", "capability"], (
        "准入链顺序错误，期望 identity 先于 capability，实际：%s" % dedup)


def test_a6_capability_domains_are_declared():
    """A6：注册表里用到的固定域必须在 capability.ALL_DOMAINS 内。"""
    for name, spec in admission.CAPABILITIES.items():
        if spec.domain is None:
            continue
        assert spec.domain in capability.ALL_DOMAINS, (
            "能力 %s 声明了未定义的域 %r" % (name, spec.domain))


# ---------------------------------------------------------------- A7 静默失败

# 允许的静默失败点：(文件, 函数) -> (允许数量, 理由)
#
# 为什么需要这份白名单：CLAUDE.md 的「任何失败不得静默」过去只能是纪律。
# 12-14 实测的三处事故都出自静默点：
#   · push_draft_for_approval `except: pass` + 无条件 notified=True
#     → 草案没推出去却报「已通知」，没人批准，第二天早上没计划，全链路无一处报错
#   · _notify `except: pass` → 告警通道坏了，所有告警凭空消失
#   · plan_approve `except: pass  # 周体检可见` → 那个「周体检」根本不存在
#
# 白名单里的每一条都必须回答：「跳过之后，故障由谁兜底？」
# 答不上来就不该静默，请改成 log.warning/error 或落台账。
SILENT_ALLOWED = {
    ("cost_guard.py", "_kill_orphan_runners"):
        (1, "熔断杀孤儿进程时个别进程已消失/权限不足，跳过不影响其余"),
    ("entropy.py", "entropy_stats"):
        (1, "统计遍历跳过坏行，单行异常不应中断整体统计"),
    ("entropy.py", "entropy_trend"):
        (1, "同上：趋势遍历跳过坏行"),
    ("eval_runner.py", "batch_health"):
        (1, "fail_open 明细 JSON 损坏则丢弃该条；ok=False 已由查询条件本身确定"),
    ("harvest.py", "harvest_claw"):
        (1, "收割跳过无法解析的行，不影响同批其他记录"),
    ("mcp_face.py", "plan_get"):
        (1, "draft_json 损坏时 draft 留空仍返回计划行（读接口降级优于整条失败）"),
    ("nightly.py", "generate_plan"):
        (1, "CancelledError：新计划已落库，取消 CLI 是预期路径而非失败"),
    ("reflector.py", "_behavior_context"):
        (1, "计划标题解析失败给空列表，下游有「今日无个人计划」兜底文案"),
    ("scheduler_obs.py", "count_fires"):
        (1, "trigger 回算异常时停止计数，返回已数到的值（不中断台账写入）"),
    ("service.py", "_db_path_of"):
        (1, "反查 db 路径失败返回空串，调用方回退到 opts['db_path']"),
}


def _enclosing_func(tree, lineno):
    best = None
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if n.lineno <= lineno <= (n.end_lineno or n.lineno):
                if best is None or n.lineno > best.lineno:
                    best = n
    return best.name if best else "<module>"


def _silent_handlers():
    """{(文件, 函数): [行号]} —— except 体内只有 pass/continue/break 的处理器。"""
    found: dict[tuple[str, str], list[int]] = {}
    for p in sorted(SRC.glob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if not isinstance(n, ast.ExceptHandler):
                continue
            body = [b for b in n.body
                    if not (isinstance(b, ast.Expr)
                            and isinstance(getattr(b, "value", None), ast.Constant))]
            if len(body) == 1 and isinstance(body[0], (ast.Pass, ast.Continue, ast.Break)):
                key = (p.name, _enclosing_func(tree, n.lineno))
                found.setdefault(key, []).append(n.lineno)
    return found


def test_a7_no_undocumented_silent_failure():
    """A7：`except: pass/continue` 必须在白名单登记，且要回答「故障由谁兜底」。

    新增一处静默失败而不加白名单 → 本测试红。
    这是把 CLAUDE.md「任何失败不得静默」从纪律变成结构。
    """
    found = _silent_handlers()
    offenders = []
    for (fname, func), lines in sorted(found.items()):
        allowed = SILENT_ALLOWED.get((fname, func))
        if allowed is None:
            offenders.append("%s::%s L%s —— 未登记，请改为 log/落台账，或加白名单说明兜底方"
                             % (fname, func, lines))
        elif len(lines) > allowed[0]:
            offenders.append("%s::%s 静默点 %d 处超过登记上限 %d（L%s）"
                             % (fname, func, len(lines), allowed[0], lines))
    assert not offenders, "存在未登记的静默失败：\n  " + "\n  ".join(offenders)


def test_a7b_silent_whitelist_entries_still_exist():
    """A7b：白名单条目对应的代码若已删除，应同步清理，避免理由腐化。

    反向断言：白名单里登记了但代码里找不到的，提示删掉。
    （不强制失败——可能是临时回滚；但列出清单便于清理。）
    """
    found = _silent_handlers()
    stale = [k for k in SILENT_ALLOWED if k not in found]
    assert not stale, (
        "白名单里以下条目在代码中已不存在，请删除以免理由腐化：%s" % stale)


# ---------------------------------------------------------------- L4 事实层：SSOT 路由与投影

import re
import textwrap

from hub import db as hubdb
from hub import projections


def _sql_text(call) -> str | None:
    """从 conn.execute(X) 调用的第一个实参里取出 SQL 文本（常量 / f-string / 拼接）。"""
    if not call.args:
        return None
    a = call.args[0]

    def flat(x):
        if isinstance(x, ast.Constant) and isinstance(x.value, str):
            return x.value
        if isinstance(x, ast.JoinedStr):
            return "".join(flat(v) for v in x.values)
        if isinstance(x, ast.BinOp):
            return flat(x.left) + flat(x.right)
        return "{}"

    txt = flat(a)
    return txt if isinstance(txt, str) and txt else None


def _write_sites():
    """扫描 src/hub/*.py 里所有写 SQL：[(文件, 表名, 行号)]。"""
    sites = []
    for p in sorted(SRC.glob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr in ("execute", "executemany", "executescript")):
                continue
            if n.func.attr == "executescript":
                continue  # 迁移脚本，db.migrate 专用
            sql = _sql_text(n)
            if not sql:
                continue
            m = re.match(r"\s*(INSERT(?:\s+OR\s+\w+)?\s+INTO|REPLACE\s+INTO|UPDATE|DELETE\s+FROM)"
                         r"\s+([A-Za-z_]\w*)", sql, re.I)
            if m:
                sites.append((p.name, m.group(2), n.lineno))
    return sites


def test_a8_every_table_write_has_a_declared_owner():
    """A8（SSOT 路由）：写某张表只允许发生在声明的属主模块内；未登记的表 → 红。

    L4 的落地方式不是把 96 处 execute 全搬进 repo.py（那是搬家，不是收敛），
    而是把「谁有权写这张表」变成可验证的声明：每张表一个属主，共享表须写明理由。
    这样新模块想写 planner 表，必须改 TABLE_OWNERS 并解释，而不是顺手 conn.execute。
    """
    sites = _write_sites()
    assert sites, "扫描不到任何写 SQL —— 断言本身失效了，请检查提取逻辑"
    owners = hubdb.TABLE_OWNERS
    undeclared = sorted({t for _, t, _ in sites if t not in owners})
    assert not undeclared, (
        "以下表被写入但未在 db.TABLE_OWNERS 声明属主：%s\n"
        "修法：在该表唯一写入口所在模块登记，或若确需多写者，列出全部文件并写明理由。"
        % undeclared)
    offenders = []
    for fname, table, lineno in sites:
        allowed, why = owners[table]
        if fname not in allowed:
            offenders.append("%s:%s 写了 %s（属主 %s：%s）" % (fname, lineno, table, allowed, why))
    assert not offenders, "越权写表：\n  " + "\n  ".join(offenders)


def test_a8b_table_owner_entries_are_not_stale():
    """A8b：登记的属主文件若已不再写该表，应清理，避免声明腐化。"""
    sites = _write_sites()
    live = {(t, f) for f, t, _ in sites}
    stale = []
    for table, (files, _why) in hubdb.TABLE_OWNERS.items():
        for f in files:
            if f not in {p.name for p in SRC.glob("*.py")}:
                stale.append("%s -> %s（文件不存在）" % (table, f))
            elif (table, f) not in live:
                stale.append("%s -> %s（文件中已无该表写点）" % (table, f))
    assert not stale, "TABLE_OWNERS 有腐化条目，请删除或更新：%s" % stale


def test_a9_projection_has_single_write_exit():
    """A9（投影唯一写出口）：除 projections.py 外，任何模块不得出现 today-plan.txt 的字面量。

    改造前 plans.approve_and_push 与 mcp_face.plan_approve 各写一遍 ssh printf，
    格式/转义/失败语义各一套；同一个投影有第二个写者，就不是投影而是副本。
    """
    doc_nodes = set()
    offenders = []
    for p in sorted(SRC.glob("*.py")):
        if p.name == "projections.py":
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if (n.body and isinstance(n.body[0], ast.Expr)
                        and isinstance(n.body[0].value, ast.Constant)
                        and isinstance(n.body[0].value.value, str)):
                    doc_nodes.add(id(n.body[0].value))
        for n in ast.walk(tree):
            if (isinstance(n, ast.Constant) and isinstance(n.value, str)
                    and id(n) not in doc_nodes and "today-plan.txt" in n.value):
                offenders.append("%s L%s: %r" % (p.name, getattr(n, "lineno", "?"), n.value[:60]))
    assert not offenders, (
        "today-plan.txt 的写入必须经由 projections.push（唯一写出口），发现散写点：\n  "
        + "\n  ".join(offenders))


def test_a10_projection_render_is_read_only():
    """A10：投影 render 函数体内不得出现写 SQL —— 投影不得反向成为权威源。"""
    write_re = re.compile(r"\s*(INSERT(?:\s+OR\s+\w+)?\s+INTO|REPLACE\s+INTO|UPDATE|DELETE\s+FROM)",
                          re.I)
    for p in projections.PROJECTIONS:
        src = textwrap.dedent(inspect.getsource(p.render))
        tree = ast.parse(src)
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                    and n.func.attr in ("execute", "executemany"):
                sql = _sql_text(n) or ""
                assert not write_re.match(sql), (
                    "投影 %s 的 render 里出现写 SQL，等于让投影反向写权威源：%r" % (p.id, sql))
