# 工作流同步说明

本目录是术语提取与公告术语反查的运行时同步副本，维护源为 `D:\codex\glossary-extraction-workflow`。业务逻辑只在维护源修改；工作台侧的同步规则维护于 `scripts/sync_workflow_sources.py`。

- 源仓库修改后只检查受影响行为，再运行 `python scripts/sync_workflow_sources.py glossary`。
- 测试在原维护源保留；`tests/` 不进入同步范围。2026-09-29 按用户要求移除工作台内已有测试副本，后续同步不再带回。
- 脚本只直接读回本次复制的文件，不生成 SHA 或全目录哈希清单。
- 同步影响工作台运行入口时，检查工作台对应的精简集成用例；不重复运行上下游整套测试。
- 具体排除项以 `TARGETS` 配置为准；产品所需 scripts、utils、templates、fixtures 保留，`SYNC.md` 在工作台侧维护。

## 2026-12-07 本地同步基线

- 维护源提交：`84b8001d7f2b5451a1cdf6d41aa46238e50ae71d`（main，「prevent candidate export from overwriting input files」）。
- 已核对工作台已有的 `glossary_extraction/candidate_export.py` 与该提交一致；本次更新基线记录。维护源在该提交的干净检出上自测通过。
