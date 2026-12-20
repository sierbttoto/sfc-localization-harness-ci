"""Terminology management and Taiwan-usage checks."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..core import ConfigError

# Mainland terms that should read differently in Taiwan Traditional Chinese.
TW_TERMS = {"軟件": "軟體", "硬件": "硬體", "鼠標": "滑鼠", "網絡": "網路", "信息": "資訊",
            "視頻": "影片", "默認": "預設", "文件夾": "資料夾", "打印": "列印", "屏幕": "螢幕",
            "激活": "啟動", "登錄": "登入", "菜單": "選單", "終端": "終端機"}

# Characters that exist only in Simplified Chinese (small, high-signal set).
SIMPLIFIED_ONLY = set("们这时来对为会样学说还没后过开关门问间应见现车长东马鸟鱼国与发电话书写")


@dataclass
class Term:
    ja: str
    zh: str
    category: str = ""
    avoid: list[str] = field(default_factory=list)


@dataclass
class Glossary:
    terms: list[Term]

    @classmethod
    def load(cls, path) -> "Glossary":
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            return cls([Term(t["ja"], t["zh"], t.get("category", ""), t.get("avoid", [])) for t in raw["terms"]])
        except (OSError, KeyError, ValueError) as exc:
            raise ConfigError(f"bad glossary {path}: {exc}") from exc

    def relevant(self, ja_text: str) -> list[Term]:
        return [t for t in self.terms if t.ja in ja_text]

    def check(self, ja_text: str, zh_text: str) -> list[tuple[str, str]]:
        """Return (code, message) problems for one translated string."""
        out = []
        for t in self.relevant(ja_text):
            if t.zh not in zh_text:
                out.append(("term-mismatch", f"「{t.ja}」應譯為「{t.zh}」"))
            for a in t.avoid:
                if a in zh_text:
                    out.append(("term-avoided", f"不得使用「{a}」（{t.ja} → {t.zh}）"))
        return out


def check_taiwan_usage(zh_text: str) -> list[tuple[str, str]]:
    out = [("mainland-term", f"「{k}」應改為「{v}」") for k, v in TW_TERMS.items() if k in zh_text]
    bad = sorted({c for c in zh_text if c in SIMPLIFIED_ONLY})
    if bad:
        out.append(("simplified-char", "含簡體字：" + "".join(bad)))
    return out
