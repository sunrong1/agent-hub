-- 2026-12-07: MCP 调用方身份维度
-- verifier_checks / plans 记录的是 MCP 写入，缺少 agent 维度则无法归因到具体实例。
ALTER TABLE verifier_checks ADD COLUMN agent_id TEXT;
ALTER TABLE plans ADD COLUMN agent_id TEXT;
