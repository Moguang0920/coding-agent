"""Heuristic user profile built from conversation, persisted as Markdown.

The profile captures stable-ish preferences (language, stack, communication
style, common task types) without an extra LLM call, so it adds no token cost.
It is injected into the system prompt and never stores secrets.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

PROFILE_FILE = Path(".agent") / "profile.md"
MAX_PROMPT_CHARS = 2500

CJK = re.compile(r"[\u4e00-\u9fff]")
TECH_KEYWORDS = {
    "Python": ("python", "pytest", "pip ", "django", "flask", "fastapi"),
    "JavaScript/TypeScript": ("javascript", "typescript", "react", "node.js", "npm ", "tsx", "jsx"),
    "Go": ("golang", "go mod", "go build", ".go"),
    "Rust": ("rust", "cargo "),
    "Java": ("java", "maven", "gradle", "spring"),
    "C/C++": ("c++", "cmake", "gcc ", "#include"),
    "SQL/数据库": ("sql", "mysql", "postgres", "redis", "sqlite", "数据库"),
    "Docker/运维": ("docker", "kubernetes", "k8s", "nginx", "deploy", "部署"),
}
TASK_PATTERNS = {
    "调试排错": ("报错", "错误", "失败", "debug", "fix", "异常", "traceback"),
    "重构优化": ("重构", "优化", "refactor", "性能", "simplify"),
    "新增功能": ("新增", "添加", "实现", "implement", "add a", "写一个"),
    "测试": ("测试", "test", "pytest", "单元测试"),
    "文档": ("文档", "readme", "注释", "document"),
    "代码审查": ("审查", "review", "检查代码"),
}


def _contains_any(text: str, words: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(word in lowered for word in words)


class UserProfile:
    def __init__(self, workdir: Path, enabled: bool = True) -> None:
        self.path = Path(workdir).resolve() / PROFILE_FILE
        self.enabled = enabled
        self.data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "languages": [],
            "stack": [],
            "styles": [],
            "tasks": [],
            "interactions": 0,
            "updated_at": "",
        }
        if not self.path.is_file():
            return data
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return data
        current = ""
        for line in text.splitlines():
            if line.startswith("## "):
                current = line[3:].strip().lower()
            elif line.startswith("- ") and current:
                value = line[2:].strip().strip("`")
                if value.startswith("(") and value.endswith(")"):
                    continue
                key = None
                for candidates, target in (
                    (("languages", "语言"), "languages"),
                    (("stack", "技术栈"), "stack"),
                    (("styles", "风格", "沟通风格"), "styles"),
                    (("tasks", "常见任务"), "tasks"),
                ):
                    if any(word in current for word in candidates):
                        key = target
                        break
                if key and value and value not in data[key]:
                    data[key].append(value)
            elif line.startswith("_更新") or "interactions" in line.lower():
                match = re.search(r"(\d+)", line)
                if match:
                    data["interactions"] = int(match.group(1))
        return data

    def observe(self, messages: list[dict[str, Any]]) -> None:
        """Update the profile from user messages in the conversation."""
        if not self.enabled:
            return
        texts = [
            str(m.get("content") or "")
            for m in messages
            if m.get("role") == "user"
        ]
        if not texts:
            return
        joined = "\n".join(texts)

        cjk_count = len(CJK.findall(joined))
        if cjk_count > 20:
            self._add("languages", "中文")
        if re.search(r"\b(the|please|fix|add|how|why|create)\b", joined, re.I):
            self._add("languages", "English")

        for name, words in TECH_KEYWORDS.items():
            if _contains_any(joined, words):
                self._add("stack", name)
        for name, words in TASK_PATTERNS.items():
            if _contains_any(joined, words):
                self._add("tasks", name)

        if len(joined) > 400:
            self._add("styles", "描述详细")
        if "直接" in joined or "简洁" in joined or "concise" in joined.lower():
            self._add("styles", "偏好简洁直接")
        if "先" in joined and ("再" in joined or "然后" in joined):
            self._add("styles", "习惯分步骤说明")

        self.data["interactions"] += len(texts)
        self.data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        self._save()

    def _add(self, key: str, value: str) -> None:
        if value not in self.data[key]:
            self.data[key].append(value)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "# User profile",
            "",
            "_Heuristically inferred from conversations; edit freely._",
            "",
            f"_Updated: {self.data['updated_at']}, interactions: {self.data['interactions']}_",
            "",
            "## 语言 / languages",
            "",
        ]
        lines += [f"- {v}" for v in self.data["languages"]] or ["- (unknown)"]
        lines += ["", "## 技术栈 / stack", ""]
        lines += [f"- {v}" for v in self.data["stack"]] or ["- (unknown)"]
        lines += ["", "## 沟通风格 / styles", ""]
        lines += [f"- {v}" for v in self.data["styles"]] or ["- (unknown)"]
        lines += ["", "## 常见任务 / tasks", ""]
        lines += [f"- {v}" for v in self.data["tasks"]] or ["- (unknown)"]
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def augment_prompt(self, base: str) -> str:
        if not self.enabled:
            return base
        parts = []
        for label, key in (
            ("语言", "languages"),
            ("技术栈", "stack"),
            ("沟通风格", "styles"),
            ("常见任务", "tasks"),
        ):
            if self.data[key]:
                parts.append(f"- {label}: {', '.join(self.data[key])}")
        if not parts:
            return base
        block = "\n".join(parts)
        if len(block) > MAX_PROMPT_CHARS:
            block = block[:MAX_PROMPT_CHARS]
        return base + f"\n\n## User profile\n{block}\n"
