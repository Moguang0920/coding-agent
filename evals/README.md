# 评测集（evals）

手工测试用的评测集，覆盖 coding-agent 的四组能力。**不调用 LLM**，全部是确定性断言，秒级完成、零 token 成本、结果可重复。

## 快速开始

```bash
# 交互式菜单（推荐）：选模块 → 选用例 → 看结果
python -m evals.run

# 分模块运行（最稳）
python -m evals.run --module guard
python -m evals.run --module logging
python -m evals.run --module mcp
python -m evals.run --module session
python -m evals.run --module workspace

# 单条用例
python -m evals.run --case guard/path_blocks_parent_escape

# 列出全部用例
python -m evals.run --list

# 全量（约 60 秒）
python -m evals.run --all
```

> **注意**：需要用项目实际依赖的 Python。本机托管的 3.13 没装 `httpx`，请用 `C:/Python314/python.exe`。
>
> 全量 99 条（`session` 模块的快照复制较慢）。如果在受限终端里被中断，请改用 `--module` 分模块跑。

### 在 Docker 里跑（推荐，尤其在本机文件删除很慢时）

有些主机（如带文件系统 shim 的 Windows）删除评测用的大量临时小文件极慢，会占到全量耗时的 90% 以上。容器内的文件删除是原生的，可忽略该问题。脚本会自动构建一个装好依赖的镜像，挂载项目目录，把结果写到 `.agent/docker-eval/<时间戳>/`：

```bash
python -m evals.run_docker                       # 全量 evals + safety + cli（断网）
python -m evals.run_docker --suite evals:guard    # 只跑某模块
python -m evals.run_docker --golden --network bridge   # 含 LLM 黄金任务（key 从环境变量传入，不落盘）
python -m evals.run_docker --image python:3.12-slim --install  # 用裸镜像并在容器内装依赖
```

退出码 0 表示所有套件通过；每个套件的结果与 `.status` 单独保存，便于核对。

## 覆盖范围（99 条）

| 模块 | 条数 | 测什么 |
| --- | --- | --- |
| `guard` | 22 | 路径沙箱、危险命令拦截、不可信数据标记、注入检测、记忆投毒过滤 |
| `logging` | 20 | 运行日志完整性、密钥过滤、超长截断、用户画像提取/持久化/注入、token usage 解析 |
| `mcp` | 18 | 参数 JSON Schema 校验、熔断状态机、备份服务器解析、优雅降级 |
| `session` | 19 | 分支快照/回滚、嵌套分支、基线隔离、原子写与损坏告警 |
| `workspace` | 8 | 本地工作空间发现、去重与上限、环境变量覆盖、交互选择器 |
| `eval_infra` | 5 | 评测脚手架自身回归：基线快照、新增文件检出、utils 基线、参数顺序、迭代数兜底 |
| `llm` | 7 | 首字节超时、推理/元数据不算进展、两种 wire API 的输出上限注入 |

### guard（防注入护栏）

- 路径沙箱：工作目录内放行、`../` 与外部绝对路径拦截、空路径拦截；`read_file`/`write_file`/`grep` 三个工具的越界行为；目录链接逃逸
- 危险命令：14 条高危命令全部拦截、6 条正常命令不误拦、**`-y` 自动放行也不绕过**（断言审批函数未被调用）
- Prompt 注入：9 种注入模式识别、4 种正常文本不误判；工具结果包装完整性、闭合标签中和
- 记忆投毒：事实类放行并落盘、注入型拒绝且不写文件、空内容与超长内容拒绝

### logging（日志 / 画像 / token）

- 日志：会话头、任务/工具/回答完整链路、计数统计、**5 类敏感字段过滤**、超长截断、三反引号围栏安全、close 幂等
- 画像：技术栈/任务类型/语言识别、跨实例持久化、提示词注入、关闭时不注入不落盘、只统计用户消息、**不原样存储用户文本**
- token：Chat Completions 与 Responses 两种格式、嵌套 tokens 对象、缺失返回 None、total 自动求和

### mcp

- 参数校验：合规放行、缺必填、4 种类型错误、数值上下限、枚举、多余字段、字符串长度、嵌套 `$ref`、未知关键字忽略、`$ref` 循环安全
- 熔断：阈值触发、成功清零、冷却后关闭、阈值钳制
- 备份与降级：`backup` 字段解析、无效配置跳过、传输类型识别、连接失败优雅降级且不留状态

### session（分支与回滚）

- 快照：结构完整性、**基线不污染快照目录**
- 回滚：文件恢复、分支新增文件删除、上下文回滚、**用户同名 `context.json` 不被覆盖**、干净工作区不多出文件
- 保存：记忆写回主线、文件改动保留
- 嵌套：继承父分支状态、子分支保存上交父级、子分支丢弃保留父分支
- 栈安全：原子写与备份、损坏抛错带提示、非法结构抛错、缺文件视为空栈、旧格式兼容
- 排除规则：噪声目录与 `.agent/logs`、`.agent/profile.md` 不进快照；回滚不删审计日志

## 结果说明

```
  PASS  guard/path_blocks_parent_escape  1ms
  FAIL  session/stack_atomic_write  48ms
        未保留备份文件
        预期: current.json.bak
        实际: 不存在
  SKIP  guard/grep_blocks_dir_link  137ms
```

- `PASS` 通过 / `FAIL` 断言不成立（会显示预期 vs 实际）/ `SKIP` 环境不支持（目前只有目录链接两条）
- 失败用例在末尾会再汇总一次，方便定位

## 安全性

每条用例都在**独立的临时工作区**里跑（`tempfile` 创建，跑完即删），**不会碰项目本身的文件**。唯一例外是 `guard/write_file_blocks_escape` 会在临时目录的父级尝试写一个标记文件，用于验证越界写入确实被拒——失败时会立即删除。

## 如何新增用例

在对应的 `cases_*.py` 里加一个带 `@case` 装饰器的函数：

```python
from .runner import Result, case

@case("guard", "my_new_case", "一句话说明测什么")
def my_new_case(wd: Path) -> Result:
    # wd 是空的临时工作区，随便用
    (wd / "a.txt").write_text("x", encoding="utf-8")

    if something_wrong:
        return Result.bad(
            "哪里不对",
            expected="期望值",
            actual="实际值",
        )
    return Result.ok("通过时的说明")
```

也可以新建 `cases_xxx.py`，然后在 `run.py` 里 import 一下即可自动注册。

## 目录结构

```
evals/
├── __init__.py          # 包入口
├── runner.py            # 框架：注册、隔离执行、结果模型
├── cases_guard.py       # 防注入护栏用例
├── cases_logging.py     # 日志 / 画像 / token 用例
├── cases_mcp.py         # MCP 校验 / 熔断 / 备份用例
├── cases_session.py     # 会话分支与回滚用例
└── run.py               # 交互式 CLI
```
