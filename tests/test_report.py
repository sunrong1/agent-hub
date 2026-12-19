from hub import report

def _seed(conn):
    conn.execute("INSERT INTO eval_cases(title,domain,prompt) VALUES('t','job','p')")
    conn.execute("INSERT INTO eval_runs(case_id,batch_id,agent,model,prompt_version,status,latency_ms) VALUES(1,'b','hermes','m','v1','ok',1000)")
    conn.execute("INSERT INTO eval_runs(case_id,batch_id,agent,model,prompt_version,status,latency_ms) VALUES(1,'b','hermes_claw','m','v1','ok',2000)")
    conn.execute("INSERT INTO eval_scores(run_id,criterion,score,scored_by) VALUES(1,'success',1,'judge')")
    conn.execute("INSERT INTO model_calls(source,source_ref,provider,model,prompt_tokens,completion_tokens,cost_currency) VALUES('hermes_statedb','r1','minimax-cn','m',100,3,'USD')")
    conn.execute("INSERT INTO verifier_checks(target,result) VALUES('vault','pass')")
    conn.execute("INSERT INTO verifier_checks(target,result) VALUES('vault','fail')")
    conn.commit()

def test_report_sections(conn):
    _seed(conn)
    text = report.weekly_report(conn)
    assert "评测矩阵" in text and "hermes" in text and "hermes_claw" in text
    assert "成本" in text and "minimax-cn" in text
    assert "门禁" in text

def test_agreement_min_sample(conn):
    _seed(conn)
    text = report.weekly_report(conn)
    assert "样本不足" in text  # judge-human 配对样本 <8 不下结论

async def test_push_weekly_remote_cmd_shell_safe(conn):
    import shlex
    _seed(conn)
    calls = []
    async def fake_exec(cmd):
        calls.append(cmd)
        class P:
            returncode = 0
            stdout = '{"sessions_total": 0, "weekly_target": {"fragment": 3, "full_mock": 1}}'
            stderr = ""
            async def wait(self): return 0
        return P()
    from hub import report
    await report.push_weekly(conn, {}, executor=fake_exec)
    send = next(c for c in calls if "hermes send" in c[-1])
    parts = shlex.split(send[-1])
    training = await report.training_section(fake_exec)
    expected = report.weekly_report(conn)[:600] + "\n== 面试训练 ==\n" + training
    assert parts[-1] == expected  # 文本必须是单一完整参数（含训练段）


async def test_push_weekly_raises_on_send_failure(conn):
    import pytest
    _seed(conn)

    class P:
        returncode = 1

        async def wait(self):
            return 1

    async def fake_exec(cmd):
        return P()

    with pytest.raises(RuntimeError):
        await report.push_weekly(conn, {}, executor=fake_exec)


async def test_push_weekly_error_includes_hermes_stderr(conn):
    """失败摘要必须落到异常消息：DB 里只有 exit 1 时无法定位根因（12-13 iLink 事故）。"""
    import pytest
    _seed(conn)

    class P:
        returncode = 1
        stderr = (b"[hermes-otel] Registered 34 hooks\n"
                  b"hermes send: Weixin send failed: iLink sendmessage "
                  b"session not ready: ret=-2\n")

    async def fake_exec(cmd):
        return P()

    with pytest.raises(RuntimeError) as ei:
        await report.push_weekly(conn, {}, executor=fake_exec)
    msg = str(ei.value)
    assert "iLink sendmessage session not ready" in msg
    assert "[hermes-otel]" not in msg


async def test_push_weekly_error_without_stderr_keeps_old_message(conn):
    _seed(conn)

    class P:
        returncode = 1

    async def fake_exec(cmd):
        return P()

    import pytest
    with pytest.raises(RuntimeError) as ei:
        await report.push_weekly(conn, {}, executor=fake_exec)
    assert "weekly report push failed: hermes send exit 1" in str(ei.value)


async def test_exec_captures_stderr_from_real_subprocess():
    p = await report._exec(["sh", "-c", "echo boom >&2; exit 3"])
    assert p.returncode == 3
    err = p.stderr.decode() if isinstance(p.stderr, (bytes, bytearray)) else p.stderr
    assert "boom" in err
