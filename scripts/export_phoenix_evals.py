"""把 hub.db 的 eval_scores 导进 Phoenix 的 evaluation_runs（对比表补上分数维度）。

映射：Phoenix task_run.output.hub_run_id -> hub.db eval_scores(run_id)
每个 criterion 一条 evaluation：name=criterion, score=0/1, annotator_kind=LLM,
explanation=judge 的 reason(note)，metadata 带 judge_model。
log_evaluation 是 upsert，重复跑安全。
"""
import datetime, json, os, sqlite3, sys

from phoenix.client import Client

HUB_DB = "/opt/hub/hub.db"
BASE = "http://127.0.0.1:6006"

sec = ""
for line in open("/opt/phoenix/auth.env"):
    if line.startswith("PHOENIX_ADMIN_SECRET="):
        sec = line.strip().split("=", 1)[1]
assert sec, "admin_secret 缺失"

client = Client(base_url=BASE, headers={"Authorization": "Bearer " + sec})

def f(o, k):
    return o.get(k) if isinstance(o, dict) else getattr(o, k, None)

c = sqlite3.connect(f"file:{HUB_DB}?mode=ro", uri=True)
c.row_factory = sqlite3.Row

# hub 判分：run_id -> [(criterion, score, judge_model, note)]
scores = {}
for r in c.execute(
        "select run_id,criterion,score,judge_model,note from eval_scores "
        "where scored_by='judge'"):
    scores.setdefault(int(r["run_id"]), []).append(
        (r["criterion"], r["score"], r["judge_model"], r["note"]))
print("[1] hub 判分记录: %d 个 run" % len(scores))

# 找 hub-eval-* dataset
dsid = None
for d in client.datasets.list(limit=30):
    if (f(d, "name") or "").startswith("hub-eval-"):
        dsid = f(d, "id")
        print("[2] dataset:", dsid, f(d, "name"))
        break
assert dsid, "找不到 hub-eval-* dataset"

total = 0
for e in client.experiments.list(dataset_id=dsid):
    eid, ename = f(e, "id"), f(e, "name")
    ran = client.experiments.get_experiment(experiment_id=eid)
    task_runs = f(ran, "task_runs") or []
    n = 0
    for tr in task_runs:
        out = f(tr, "output") or {}
        hub_run_id = out.get("hub_run_id")
        if hub_run_id is None:
            continue
        for crit, sc, jm, note in scores.get(int(hub_run_id), []):
            # note 里若是 judge_degraded/judge_error 前缀，说明该条不可信，标注出来
            explanation = (note or "")[:200]
            client.experiments.log_evaluation(
                experiment_run_id=f(tr, "id"),
                name=crit,
                annotator_kind="LLM",
                score=float(sc) if sc is not None else None,
                explanation=explanation or None,
                metadata={"judge_model": jm, "hub_run_id": hub_run_id,
                          "source": "hub.db eval_scores"},
                start_time=datetime.datetime.now(datetime.timezone.utc),
                end_time=datetime.datetime.now(datetime.timezone.utc),
            )
            n += 1
    total += n
    print("[3] %-12s task_runs=%d evaluations=%d" % (ename, len(task_runs), n))

print("[4] 合计写入 evaluations:", total)
print("[5] 对比表:", client.experiments.get_dataset_experiments_url(dsid))

# 回读验证
print("[6] 回读验证:")
for e in client.experiments.list(dataset_id=dsid):
    ran = client.experiments.get_experiment(experiment_id=f(e, "id"))
    ev = f(ran, "evaluation_runs") or []
    print("    %-12s evaluation_runs=%d" % (f(e, "name"), len(ev)))
    for x in ev[:3]:
        # phoenix client 3.8: score 在 x.result.score，不在顶层 f(x,"score")
        res = f(x, "result") or {}
        sc = res.get("score") if isinstance(res, dict) else getattr(res, "score", None)
        print("      name=%s score=%s annotator=%s" % (
            f(x, "name"), sc, f(x, "annotator_kind")))
print("EXPORT_EVAL_DONE")
