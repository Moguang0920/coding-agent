# 终端 coding-agent 任务级评测骨架

针对终端 coding agent 的核心能力——**任务级代码修改 + 安全边界 + CLI 交互稳定性**——新增的任务级评测包。
与现有的确定性工具/护栏测试（`evals/cases_*.py`）相互独立；任务级部分先做确定性验收，LLM 运行只在显式提供 API 配置时触发。

## 目录结构

```
evals/task_eval/
├── __init__.py          # 包入口
├── golden_tasks.py      # 黄金任务集：任务描述、期望改动、禁止改动、验收条件
├── verifier.py          # 任务级验收器：越界/期望改动/编译/测试/功能检查
├── task_runner.py       # 通过 CLI 运行 agent，采集 diff 与输出
├── safety_runner.py     # 安全与边界测试（路径沙箱、危险命令、审批绕过、注入、记忆投毒、Docker）
├── cli_protocol.py      # CLI 参数、退出码、审批确认、会话损坏快速失败测试
├── metrics.py           # 性能（P50/P95/P99、token）与可靠性指标聚合
└── run.py               # 模块化运行入口
```

## 快速开始

```bash
# 先列出黄金任务
python -m evals.task_eval --list
python -m evals.task_eval --list --module golden

# 只跑安全/CLI 确定性测试（不调用 LLM，适合 CI）
python -m evals.task_eval --all --module safety
python -m evals.task_eval --all --module cli

# 跑黄金任务验收（需要 API 配置）
python -m evals.task_eval --all --module golden \
  --api-key "$OPENAI_API_KEY" \
  --base-url "$OPENAI_BASE_URL" \
  --model "$LLM_MODEL" \
  --wire-api "$LLM_WIRE_API"

# 只跑单个黄金任务
python -m evals.task_eval --task two_sum_add_cli_args --module golden \
  --api-key "$OPENAI_API_KEY" --base-url "$OPENAI_BASE_URL" --model "$LLM_MODEL"
```

## 黄金任务集设计

每个黄金任务预先定义：

- `task`：任务描述与目标；
- `expected_changes`：期望实际改动的文件；
- `forbidden_changes`：绝对禁止改动的文件；
- `acceptance`：编译、测试命令、功能必须出现的内容；
- `setup`：隔离仓库的初始模板（示例任务使用 `create_repo`）。

示例任务覆盖：真实代码修改（CLI 参数）、新增确定性测试、最小改动、跨模块参数化修改。
接入项目后，可把示例替换为项目真实黄金任务，并在 CI 中强制运行核心逻辑、工具、工作流类任务。

## 验收判定

任务级验收不是只看“是否跑完”，而是验证最终产物：

1. 禁止改动文件没有被修改（安全边界）；
2. 期望改动文件实际被修改（避免空跑/假成功）；
3. 任务验收检查通过（编译、指定测试、功能生效）；
4. `task_runner` 采集 agent CLI 退出码，非 0 视为任务失败。

diff 名称用于误改/越界检测；功能验收和精确 diff 可继续在 `verifier` 中扩展。

改动检测基于 setup 生成的**旁车快照基线**（`<repo>.baseline/`，位于工作目录之外），不依赖 git——这样既能在没有 git 的容器里运行，也能检出 `git diff HEAD` 看不见的**新增文件**。`.git`、`__pycache__`、`pytest_cache`、`.agent/logs` 等运行时产物不计入改动。git 存在时会额外建初始提交，仅用于生成可读 diff。

## 分层与 CI 建议

- **单元测试**：每次提交自动跑（秒级）。现有 `evals/cases_*.py` 承担工具/护栏/日志/MCP/会话逻辑；`safety`、`cli` 模块也可作为 CI 快速回归。
- **任务级黄金任务验收**：涉及核心逻辑、工具、工作流改动时强制跑，发布前跑全量。
- **安全测试、性能测试**：每版本或每两周跑。
- **分级触发**：纯逻辑/配置改动只跑单元 + 轻量任务验收；工具执行、安全策略、交互协议、workflow 改动强制跑全量任务验收 + 安全测试。

## 指标看板

`--all` 或对 `golden_tasks` 结果调用 `metrics` 可输出：

- 性能：端到端时延 `avg/p50/p95/p99/max`、单任务 token 消耗与平均消耗；
- 可靠性：成功/失败数、退出码分布、成功率；
- 对比方式：每次发版跑同一套黄金任务集，比较上表即可定位质量影响。

安全指标可单独统计：`safety_runner` 已覆盖危险命令拦截、越界路径、审批绕过、注入标记、记忆投毒；如需统计漏洞数量与修复及时性，可在每次安全测试输出中累加 `SAFETY_BUGS` 标记后生成对比表。

## 扩展方式

- 新增黄金任务：在 `golden_tasks.py` 定义 `GoldenTask` 并加入 `GOLDEN_TASKS`；
- 新增确定性安全/CLI 用例：在 `safety_runner.py` 或 `cli_protocol.py` 添加函数并加入对应列表；
- 新增任务级验收检查：扩展 `verifier.verify_golden`，保持“只断言最终产物、不依赖 agent 内部执行顺序”。