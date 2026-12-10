# 会话分支与回滚：实现详解

这份文档解释 coding-agent 的 `/back_up` 与 `/end_session` 是怎么做到的：什么被保存、存在哪里、命令执行时数据怎么流动、为什么这样设计，以及边界在哪。

---

## 1. 它解决什么问题

交互模式下，一次任务往往会改动文件、往长期记忆里写东西、在对话里积累大量上下文。如果你只想"试试看"，传统做法要么靠 git 手动 stash/commit，要么改坏了只能凭记忆撤销。

这套机制把"试一次"变成一个原子的、**可丢弃的隔离分支**：

- 打 `/back_up`：把当前全部状态拍一张快照，然后进入分支；
- 在分支里随便试：新对话和新记忆写进独立文件，不污染主线；
- 打 `/end_session`：二选一——**保存**（成果转正）或**丢弃**（整体回滚到快照那一刻）。

关键点：它不依赖 git，也不要求工作目录是个仓库。所有状态都在 `.agent/session/` 里，按文件粒度恢复。

---

## 2. 核心思路：三层状态 + 一个分支栈

一个 agent 会话的"完整状态"由三层构成，缺一不可：

| 层       | 在运行时是什么                        | 存在哪个文件                                   |
| ------- | ------------------------------ | ---------------------------------------- |
| **文件**  | 工作目录里的源码、配置、数据等                | 由快照目录 `snapshot/` 保存一份完整副本               |
| **上下文** | `Agent.messages`，即发给 LLM 的消息列表 | `context.json`（精确）+ `context.md`（可读）     |
| **记忆**  | 长期记忆文本                         | `.agent/memory.md`（主线）或分支自己的 `memory.md` |

只要这三层都能被"冻结"和"还原"，回滚就是完整的。分支之间用**栈**组织：栈顶是当前分支，弹栈就回到父级。这样天然支持嵌套。

---

## 3. 磁盘上的样子

一次 `主线 → A → B` 的嵌套分支，目录结构是这样的：

```
<workdir>/
├── main.py                          # 工作文件（被快照的对象）
├── .agent/
│   ├── memory.md                    # 主线记忆（分支激活时冻结不动）
│   └── session/
│       ├── current.json             # {"stack": ["<id-A>", "<id-B>"]}
│       ├── current.json.bak         # 上一次的栈（原子写前自动备份）
│       ├── <id-A>/
│       │   ├── meta.json            # id / parent / depth / state / created_at / ended_at
│       │   ├── snapshot/            # A 开始时的完整文件树副本（含 .agent/memory.md）
│       │   ├── baseline/            # 对话基线（不可变，绝对不放在 snapshot/ 里）
│       │   │   ├── context.json
│       │   │   └── context.md
│       │   ├── context.json         # A 的当前对话（每轮更新）
│       │   ├── context.md           # 同上，人类可读版
│       │   └── memory.md            # A 的记忆（A 激活时 agent 写这里）
│       └── <id-B>/
│           ├── meta.json            # parent = <id-A>, depth = 2
│           ├── snapshot/            # B 开始时（继承 A 状态后）的文件树
│           ├── baseline/            # B 的对话基线
│           ├── context.json         # B 的当前对话
│           ├── context.md
│           └── memory.md            # B 的记忆，初始复制自 A/memory.md
```

几个设计细节：

- **`snapshot/` 里有一份 `.agent/memory.md`**：因为快照遍历的是整个工作目录。但 `.agent/session/` 整个被排除（`_is_noise` 判定 `parts[:2] == ('.agent','session')`），否则快照会包含快照，无限递归、体积暴涨。
- **噪声文件被跳过**：`.git/`、`__pycache__/`、`*.pyc`、`*.pyo`。这些不是"状态"，不需要回滚。`.agent/logs/` 也被排除——运行日志是审计记录，回滚项目状态时不应该把它一起抹掉。
- **对话存两份**：`context.json` 是 `Agent.messages` 的 JSON 序列化，用来精确恢复；`context.md` 是把同一份数据渲染成 Markdown  transcript，方便人肉查看。
- **基线对话单独存一份**：放在 `baseline/`，不在 `snapshot/` 里。原因是 `_restore_files` 把 `snapshot/` 下的每个文件都当作工作区文件恢复——如果基线上下文放在那里，每次回滚都会在工作区根目录凭空生成 `context.json` / `context.md`，还可能覆盖用户自己的同名文件。分支根目录下的 `context.json` 每轮更新，`baseline/` 里的在 `/back_up` 后不再改动，丢弃时用它恢复"进入分支那一刻"的对话。
- **`current.json` 原子写 + 损坏告警**：写入时先备份旧的 `current.json.bak`，再写临时文件并用 `os.replace` 原子替换，避免半截 JSON。读取时，文件不存在是正常空栈；文件存在但损坏或结构非法则抛 `SessionStateError` 并提示备份路径，绝不静默返回空栈——否则所有分支会被无声丢弃并泄漏到主线。`_read_stack()` 仍兼容早期单分支版本的 `{"active": id}` 格式。

---

## 4. 命令执行时数据怎么流动

### 4.1 `/back_up`：拍照并压栈

由 `SessionManager.back_up()` 完成，步骤：

1. `parent_id = active_id` —— 记住当前栈顶（主线则为 `None`）。
2. 生成 `branch_id`：时间戳 + 微秒（`%Y%m%d-%H%M%S-%f`），避免同一秒内连续 back_up 撞名。
3. `_snapshot_files()`：清空并重建 `snapshot/`，把工作目录所有非噪声文件复制进去。
4. `_write_context()` 写两份对话：分支根目录（可变）和 `snapshot/`（不可变基线）。
5. 把**当前活跃记忆文件**的内容复制到分支的 `memory.md`。注意这里用的是 `current_memory_path()`，而不是固定的主线路径——嵌套时当前活跃的是父分支的记忆。
6. 写 `meta.json`（`parent`、`depth`、时间、文件数）。
7. `_write_stack(stack + [branch_id])`：新分支压栈。

回到 `main.py`，紧接着调用 `agent.use_memory_file(session.current_memory_path())`，把 agent 的记忆写入目标切到新分支。从这一刻起，主线 `.agent/memory.md` 冻结，记忆工具写的是分支文件。

### 4.2 分支期间：只写分支，不碰主线

每完成一轮任务，`main.py` 调用 `session.persist_context(agent.messages)`，把对话写进**栈顶分支**的 `context.json` / `context.md`。

对话本身仍然追加在内存的 `Agent.messages` 里（它是连续的一段对话），但持久化副本落在分支目录。记忆则因为 `MemoryStore.path` 已切换，自然写进分支的 `memory.md`。

### 4.3 `/end_session` 保存：成果上交给父级

`SessionManager.end_session(save=True, messages)`：

1. 算出 `parent_id = stack[-2]`（栈顶下面那个），顶层则为 `None`。
2. **记忆上交**：把分支 `memory.md` 的内容写到父级记忆文件——有父分支就写 `父分支/memory.md`，没有就写主线 `.agent/memory.md`。
3. **刷新归档**：重建当前分支的 `snapshot/` 和基线对话，让归档反映最终状态（文件本身保持现状，因为成果要被"采纳"）。
4. `result = messages`：把分支的对话作为返回值，交给调用方继续用。
5. `meta.json` 的 `state` 标成 `saved`，记下 `ended_at`。
6. `_write_stack(stack[:-1])`：弹栈。

`main.py` 拿到返回的 `messages` 后调用 `agent.reset_context(messages)` 和 `agent.use_memory_file(session.current_memory_path())`：对话回到父级继续，记忆写入目标也切回父级（或主线）。

### 4.4 `/end_session` 丢弃：只回滚这一层

`save=False` 时：

1. `_restore_files(snapshot/)`：比较快照基线集合和当前工作目录文件集合——
   - 分支期间**新建**、基线里没有的文件 → 删除；
   - 基线里的所有文件 → 用快照副本覆盖回去。
2. `result = baseline/context.json`：对话回到进入分支时的基线。
3. `state` 标成 `discarded`，弹栈。

父分支的快照和记忆从没被改动，所以丢弃子分支不会波及父级。

### 4.5 嵌套：为什么用栈就够

每层分支只做两件事：记住 `parent`，结束时只操作自己这一层。于是：

- **保存子分支** → 成果写进父分支的记忆、对话回到父分支；父分支继续运行，父分支的快照不变。
- **丢弃子分支** → 只恢复子分支的快照，父分支的文件和记忆原封不动。
- **丢弃父分支** → 恢复父分支快照，会连带丢弃它下面所有子分支的成果（因为文件状态是从父分支开始时的样子恢复的）。

`exit` 时如果栈非空，`main.py` 会用 `while session.is_active` 从内到外逐层询问，避免留下悬空分支。

---

## 5. 代码走读

### 5.1 `agent/session.py`

| 成员                                       | 作用                     |
| ---------------------------------------- | ---------------------- |
| `_is_noise()` / `_iter_files()`          | 定义哪些文件参与快照，并遍历相对路径     |
| `_read_stack()` / `_write_stack()`       | 分支栈的读写，含旧格式兼容          |
| `active_id` / `depth` / `parent_id()`    | 从栈派生出当前分支、层级、父分支       |
| `current_memory_path()`                  | 当前应该写入的记忆文件（栈顶分支或主线）   |
| `back_up()`                              | 快照 + 压栈，见 4.1          |
| `persist_context()`                      | 每轮把对话写进当前分支            |
| `end_session()`                          | 保存/丢弃 + 弹栈，见 4.3 / 4.4 |
| `_snapshot_files()` / `_restore_files()` | 文件树的复制与恢复算法            |

### 5.2 `agent/agent.py`：两个切换方法

分支切换后，必须让 Agent 本身指向新的状态源。这里有两个专门的方法：

```python
def reset_context(self, messages):
    """替换对话，并用当前记忆重建系统提示词。"""
    self.messages = [
        {"role": "system", "content": self.memory.augment_prompt(self.base_prompt)}
    ] + [m for m in messages if m.get("role") != "system"]

def use_memory_file(self, path):
    """把记忆切到另一个文件，并重建系统提示词。"""
    self.memory.set_path(path)
    self.messages[0]["content"] = self.memory.augment_prompt(self.base_prompt)
```

**为什么要重建系统提示词？** 因为系统提示词里注入了长期记忆（`augment_prompt()` 会把记忆文本附在末尾）。如果只换文件不重建，LLM 看到的还是旧记忆，主线/分支的隔离就漏了。`reset_context()` 还会丢掉传入消息里的旧 `system` 消息，用当前记忆重新生成一条，避免记忆重复注入。

### 5.3 `agent/memory.py`

`MemoryStore` 新增 `set_path()`，让同一个存储对象可以在运行时改指向：

```python
def set_path(self, path: Path) -> None:
    self.path = Path(path)
```

这样工具分发器 `ToolContext.memory` 持有的还是同一个对象引用，不需要重建上下文——切换对工具层是透明的。

### 5.4 `main.py`：命令接入

交互循环里在普通任务之外识别三个命令：

- `/back_up` → `back_up()` + `use_memory_file()`
- `/end_session` → 询问 `save` → `end_session()` + `reset_context()` + `use_memory_file()`
- `exit` / `quit` → 栈非空时逐层结束

`ask_yes_no()` 负责弹窗式确认（空输入默认否）。一次性任务模式（`python main.py "任务"`）不进入这个循环，因此不受影响。

---

## 6. 关键设计决策与权衡

**为什么自建快照，不用 git？** 用户要存档的"上下文"和"记忆"不是 git 能管理的对象；而且工作目录未必是仓库。自建目录可以一次性覆盖三层状态，且恢复逻辑完全可控。

**为什么回滚按文件粒度，而不是增量日志？** 实现简单、可预测：全量复制 + 全量覆盖。代价是快照占空间，且大仓库会比较慢。对这类 agent 项目（通常几千行代码）完全可接受。

**为什么分支记忆写独立文件，而不是共用 `.agent/memory.md`？** 共用会导致分支里 `memory add` 直接污染主线，丢弃时无法还原。独立文件让主线记忆天然冻结，丢弃分支只需切回路径。

**为什么对话要存两份（`json` + `md`）？** `json` 保证精确恢复（消息结构、tool_calls、参数都能原样拿回），`md` 给人看。两者由同一个 `_write_context()` 生成，不会不一致。

**为什么基线对话放在独立的 `baseline/` 而不是 `snapshot/` 或分支根目录？** 放分支根目录会被每轮 `persist_context()` 覆盖，丢弃时拿不到进入分支那一刻的对话；放 `snapshot/` 更糟——`_restore_files` 把该目录的每个文件都当工作文件恢复，回滚时会在工作区凭空生成 `context.json`/`context.md` 并可能覆盖用户同名文件。独立的 `baseline/` 同时满足"不可变"和"不参与文件恢复"。

**`current.json` 为什么用栈而不是单指针？** 单指针无法表达嵌套层级，也就无法定义"结束子分支回到哪"。栈让"父级"变成 `stack[-2]`，弹栈即返回，逻辑自洽。

---

## 7. 一次完整旅程（具体例子）

假设主线记忆是 `M0`，文件 `app.py` 是 `v0`：

```
主线:  memory=.agent/memory.md(M0)  file=app.py(v0)  messages=[sys,u0]

/back_up → 分支 A
  快照: snapshot/app.py=v0, baseline/context.json=[sys,u0]
  A/memory.md 复制自主线 = M0
  agent 记忆写入目标 → A/memory.md

在 A 里试: app.py 改成 v1, memory add → A/memory.md 变成 M1, 对话 +a1

/back_up → 分支 B（嵌套）
  B/memory.md 复制自 A/memory.md = M1   ← 继承的是父分支记忆
  B/snapshot/app.py = v1                 ← 继承的是父分支文件
  agent 记忆写入目标 → B/memory.md

在 B 里试: app.py 改成 v2, 新建 tmp.txt, memory → M2, 对话 +b2

/end_session 选「保存」
  B/memory.md(M2) → 写回 A/memory.md
  B 对话返回，agent 记忆目标 → A/memory.md
  工作目录保持 v2（成果被采纳）

/end_session 选「丢弃」（结束 A）
  从 A/snapshot 恢复: app.py 回到 v0, tmp.txt 被删除
  对话回到 [sys,u0]，记忆目标 → .agent/memory.md(M0)
  等于 A 和 B 的所有改动都被撤销
```

这个例子对应 smoke test 里覆盖的路径之一。

---

## 8. 边界、局限与已知行为

- **噪声文件不回滚**：`.git/`、`__pycache__/`、`.pyc` 等不进入快照，分支期间对它们的改动不会被撤销。
- **顶层保存"覆盖原来的备份"**：保存后会刷新该分支自己的 `snapshot/`，让归档反映最终状态；但不会改写父分支的快照，因此父分支丢弃时仍会回滚到父分支开始时的状态。
- **文件恢复是破坏性的**：丢弃会删除分支期间新建的文件、覆盖被修改的文件。这是"完整回滚"的应有之义，但意味着分支里手工创建的临时文件也会消失。
- **嵌套深度没有硬限制**，但每层都是一份全量文件快照，深嵌套会放大磁盘占用。
- **仅交互模式生效**：斜杠命令在一次性任务模式里不解析。
- **`.agent/` 已在 `.gitignore` 中**，快照不会被误提交。

---

## 9. 怎么验证

实现后跑过两类检查：

1. `python -m py_compile main.py agent/*.py` —— 语法检查。
2. 临时目录 smoke test —— 用 `tempfile` 造一个隔离工作目录，直接实例化 `SessionManager`，覆盖：
   - 一级 `back_up`、嵌套 `back_up` 与状态继承
   - 子分支保存回父分支（记忆写回、对话返回、文件保留）
   - 父分支丢弃回滚（含删除分支期间新建文件）
   - 子分支丢弃后父分支仍保持激活
   - 旧 `{"active": id}` 格式兼容

所有路径通过。测试脚本是临时的，验证后已删除，不留在项目里。
