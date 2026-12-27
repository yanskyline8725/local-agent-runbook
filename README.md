# Local Agent Runbook

A local DBOS + SQLite prototype for recovering interrupted work without blindly repeating an external action.

**如果进程在发出动作后、收到回执前崩溃，重启时该怎么办？** 这个原型将“已尝试”“已完成”“已验证”和“人已接受”分别记账。外部结果无法确认时，流程停在 `UNKNOWN`，由使用者决定如何处理。

当前版本提供两个固定阶段、一个合成执行器和可重放的故障测试。示例不调用模型，无需模型密钥。

## 五分钟演示

在 Windows PowerShell 验证。需要 Python 3.13 与 [uv](https://docs.astral.sh/uv/)。首次安装依赖需要网络。到仓库根目录打开两个终端。

**终端 A** 创建一次运行，保持前台进程开启。

```powershell
uv sync --locked --python 3.13
uv run --no-sync runbook run --task examples/recovery-demo/task.json
```

第一条运行消息包含 `run_id` 和 `run_dir`。看到第一次 `review.opened` 后，在终端 B 输入该 ID，查看计划。确认是自己的演示任务后再批准。

```powershell
$runId = Read-Host 'run_id'
uv run --no-sync runbook status $runId
uv run --no-sync runbook resume $runId --decision approve
```

第二次出现 `review.opened` 后，核对运行目录中的产物与验证结果。确认演示结果符合预期后执行以下命令。等终端 A 显示 `ACCEPTED`，再生成报告。

```powershell
uv run --no-sync runbook resume $runId --decision accept
uv run --no-sync runbook report $runId --format markdown
```

| 观察点 | 意义 |
|---|---|
| 合成回执记录完成 | 执行器已返回，结果仍需要检查 |
| 审查期间产物变化 | 旧确认失效，需要重新核对 |
| 动作可能已执行但没有确切回执 | 标记 UNKNOWN，避免静默重发 |
| 重启后恢复 | 已持久化完成的阶段可跳过，重启不重置尝试上限 |

## 复现中断与恢复

```powershell
uv run --no-sync python -m unittest discover -s tests -v
```

[恢复测试](tests/test_recovery.py)在临时目录启动独立工作进程，等到指定证据后终止该测试进程并恢复。[审查时序测试](tests/test_review_windows.py)覆盖确认与状态写入之间的中断。外部动作由本地测试程序模拟。

- 查看进度用 `runbook status ID --watch`。停止观察不会取消工作。
- 停止运行用 `runbook stop ID`。恢复中断的运行前先核对状态，再用 `runbook resume ID`。
- 结果未知时，显式重试可能重复产生外部效果。先向外部系统查证。演示不提供跨系统的恰好一次执行保证。

## 范围与数据

每次运行由一个执行者负责。暂无真实 Agent 接入、跨任务并发控制或完整的费用与超时约束。运行数据保存在本机 `.runbook/`，可能含路径与反馈，分享前请检查。仅使用可信任务文件。

使用 [DBOS](https://docs.dbos.dev/python/programming-guide) 持久化执行状态。开发与测试使用了 AI 工具。项目采用 [MIT](LICENSE)。
