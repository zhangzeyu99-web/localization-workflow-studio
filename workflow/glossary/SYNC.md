# 同步说明（请勿直接修改本目录）

本目录是术语提取工作流的**同步产物**，不是维护源。

- 维护源（single maintenance source）：`D:\codex\glossary-extraction-workflow`（远端 https://github.com/zhangzeyu99-web/glossary-extraction-workflow ）
- 职责：项目 brief 生成 + 术语提取/公告术语反查。
- 同步方向：只允许 源仓库 → 本目录。任何直接改本目录的行为都是错误，会在下次同步时被覆盖。

## 给 AI/Agent 的规则

1. 需要改术语提取逻辑时：到 `D:\codex\glossary-extraction-workflow` 修改，跑 `python -m pytest -q`（44+）和 harness fixtures 全绿。
2. 源仓库提交后，在 studio 仓库根执行统一同步脚本：

```powershell
python scripts/sync_workflow_sources.py glossary
```

3. 脚本复制后直接读回本次更新的文件（失败即非零退出）；不计算额外文件或目录哈希。
4. 上游测试在维护源验证；同步后仅运行受影响的 Studio 集成用例，不以本目录镜像测试作为后续同步门禁。本次只修订规范，不改变既有术语运行时与测试发布状态。
5. 同步范围以 `scripts/sync_workflow_sources.py` 的 `TARGETS` 为准，排除上游 `tests/`、仓库管理文件、缓存和过程目录；`SYNC.md` 在 Studio 侧维护。本次不删除既有术语镜像测试，也不新增测试镜像。

## 当前同步基线

- 源版本：见本目录 `VERSION` 与 `CHANGELOG.md`（随同步带入）。
- 最近一次同步：2026-07-09（统一脚本接管，此前为 robocopy 手工命令）。
