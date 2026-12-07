# 工作流同步说明

本目录是翻译、QA、回填与交付的运行时同步副本，维护源为 `D:\project\localization-workflow-project`。业务逻辑只在维护源修改；工作台侧的同步规则维护于 `scripts/sync_workflow_sources.py`。

- 用户授权同步后，从通过受影响验证并已提交的源版本运行 `python scripts/sync_workflow_sources.py localization`；源工作区有无关改动时，使用该提交的干净检出，不混入未发布内容。
- 上游测试在原维护源保留；`tests/` 不进入同步范围，也不恢复已有镜像测试副本。工作台自己的集成测试继续保留。
- 脚本只直接读回本次复制的文件，不生成 SHA 或全目录哈希清单。
- 同步影响工作台运行入口时，检查工作台对应的精简集成用例；不重复运行上下游整套测试。
- 纯规则由 `scripts/sync_large_text_product_rules.py` 生成；新增依赖须经产品/上游行为一致性与实际 subprocess 入口验证，不只检查复制成功。
- 具体排除项以 `TARGETS` 配置为准；产品所需 scripts、utils、templates、fixtures 保留，`SYNC.md` 在工作台侧维护。

## 2026-12-07 本地同步基线

- 维护源提交：`cd1ab1374a9bde5724577877c72e40ae41ddcf38`（main，含 8c4d4b6 之后的 bbc6a26、17dd92e、b0cb1ff、2f91e57、fdba575、cd1ab13），从 `git archive` 干净检出同步；未带入维护源工作区未提交改动，也未带入尚未合入 main 的 `fix/narrative-review-gates`。
- 同步 24 个文件，新增 `utils/relay_wire_integrity.py`、`utils/xlsx_layout_probe.py`。产品纯规则生成器补齐上游新依赖（`_markup_surfaces`、`wire_markers_changed`、`normalize_language_code`、`GENERIC_ROLE_SOURCES`、`TRANSLATION_ERROR_VALUES`），新增生成文件 `relay_wire_integrity.py`、`localization_quality_policy.py`。
- 已验入口：`scripts/sync_large_text_product_rules.py --check` 零漂移；Ruff 通过；`backend/tests` 全量与浏览器 `npm run e2e` 通过；维护源在 cd1ab13 干净检出上自测通过。
- 上述为本地集成验收；不包含线上部署、真实模型质量验收或客户任务重跑。

## 2026-11-16 本地同步基线（历史）

- 维护源提交：`8c4d4b6969f73957951e3d58fb99d9639208cd8c`，从该提交的干净检出同步；未带入维护源其他未提交改动。
- 已验入口：`scripts/sync_large_text_product_rules.py --check` 零漂移；`backend/tests/test_workflow_rule_sync.py` 校验结构、数量及共享术语规则一致性。
- 实际接口验收：`test_workflow_e2e.py` 的英文翻译、公告多语和已有译文 QA；完成任务复用同时校验输入/语言、持久化响应、成功记录及实际成品。输入、响应或成品被修改，以及已生成 raw 文件但未完成验收的重试，均拒绝覆盖与重译并保留文件。
- 上述为本地集成验收；不包含线上部署、真实模型质量验收或客户任务重跑。
