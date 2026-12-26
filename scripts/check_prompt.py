#!/usr/bin/env python3
"""Mechanical checks for a 45-second Kling 4.5 Preview prompt.

Only the standard library is used. This script checks structure, reports shot
durations, flags potentially overloaded action blocks as warnings, and checks
known API length limits; it does not judge story quality or guarantee generation
results.

Exit codes: 0 = no hard errors (warnings allowed), 1 = prompt failed checks,
2 = input or usage error.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Optional

HEADER_RE = re.compile(r"^\s*\[(\d{2}):(\d{2})[–—\-~至](\d{2}):(\d{2})\]\s*(.*)$")
SECTION_RE = re.compile(r"^\s*(?:【[^】]{1,24}】|#{1,6}\s)")
FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})")
FENCE_CLOSE_RE = re.compile(r"^\s*(`{3,}|~{3,})\s*$")
DURATION_RE = re.compile(r"(?<!\d)45\s*(?:秒|[sS](?![A-Za-z]))")
PLACEHOLDER_RES = [
    re.compile(r"<\s*[^<>\n]{1,40}>"),
    re.compile(r"＜[^＜＞\n]{1,40}＞"),
    re.compile(r"〈[^〈〉\n]{1,80}〉"),
    re.compile(r"〔[^〔〕\n]{1,80}〕"),
    re.compile(r"\{\{[^{}\n]{1,40}\}\}"),
    re.compile(r"\[\[[^\]\n]{1,60}\]\]"),
    re.compile(r"\[[^\]\n]*…{2,}[^\]\n]*\]"),
    re.compile(r"(?<![A-Za-z])(?:TODO|TBD|FIXME)(?![A-Za-z])", re.IGNORECASE),
    re.compile(r"待补充|待填写|请填写|自行填写|占位符|（占位）|\(占位\)"),
]

API_ENGLISH_LIMIT = 52_000
API_NON_ENGLISH_LIMIT = 22_000
# Heuristic only: action words or weapon/combat terms inside a long block
# deserve a human look. A hit is never a hard error, and a single mention of a
# weapon in a calm long shot can be ignored after review.
ACTION_HINT_RE = re.compile(
    r"打斗|搏斗|战斗|厮杀|激战|决斗|交锋|交手|追逐|追赶|突进|冲刺|出招|"
    r"连刺|直刺|横斩|斜劈|劈砍|格挡|闪避|夺刃|反杀|中剑|中刀|命中|受击|"
    r"刺入|刺空|斩向|砍向|扣住手腕|反拧|送剑|举剑|挥剑|出手|出剑|拔剑|"
    r"剑|刀|匕首|长枪|棍棒|铁棍|鞭|斧|弓箭|出拳|挥拳|拳打|踢|踹|擒拿|"
    r"锁喉|过肩摔|飞扑|前扑|欺身"
)
ACTION_LONG_SECONDS = 4


def fenced_blocks(text: str) -> list[str]:
    """Return fenced code block bodies from Markdown-like text."""
    lines = text.splitlines()
    blocks: list[str] = []
    i = 0
    while i < len(lines):
        opening = FENCE_OPEN_RE.match(lines[i])
        if not opening:
            i += 1
            continue
        marker = opening.group(1)
        fence_char, fence_len = marker[0], len(marker)
        body: list[str] = []
        i += 1
        while i < len(lines):
            closing = FENCE_CLOSE_RE.match(lines[i])
            if closing:
                close = closing.group(1)
                if close[0] == fence_char and len(close) >= fence_len:
                    break
            body.append(lines[i])
            i += 1
        blocks.append("\n".join(body))
        i += 1
    return blocks


def has_time_header(text: str) -> bool:
    return any(HEADER_RE.match(line) for line in text.splitlines())


def extract_prompt(text: str, raw: bool = False) -> tuple[str, str]:
    """Pick the first fenced block containing timecodes, else the whole text."""
    if raw:
        return text.strip(), "全文（--raw）"
    blocks = fenced_blocks(text)
    for number, block in enumerate(blocks, start=1):
        if has_time_header(block):
            return block.strip(), f"Markdown 第 {number} 个围栏代码块"
    return text.strip(), "全文"


def parse_blocks(prompt: str) -> list[dict]:
    """Parse [mm:ss–mm:ss] headers and the non-empty prose below each one."""
    blocks: list[dict] = []
    current: Optional[dict] = None

    def finish() -> None:
        nonlocal current
        if current is not None:
            current["body"] = "\n".join(current.pop("parts")).strip()
            blocks.append(current)
            current = None

    for line_number, line in enumerate(prompt.splitlines(), start=1):
        header = HEADER_RE.match(line)
        if header:
            finish()
            start_minutes, start_seconds = int(header.group(1)), int(header.group(2))
            end_minutes, end_seconds = int(header.group(3)), int(header.group(4))
            start = start_minutes * 60 + start_seconds
            end = end_minutes * 60 + end_seconds
            current = {
                "line": line_number,
                "start": start,
                "end": end,
                "invalid_seconds": start_seconds > 59 or end_seconds > 59,
                "parts": [header.group(5).strip()],
            }
            continue
        if current is not None:
            if SECTION_RE.match(line):
                finish()
            else:
                current["parts"].append(line.strip())
    finish()
    return blocks


def meaningful_length(body: str) -> int:
    """Count body characters after dropping whitespace and bare punctuation."""
    return len(re.sub(r"[\s。，、；：…—–\-·!！?？]+", "", body))


def fmt_time(seconds: int) -> str:
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def check(prompt: str) -> tuple[list[str], list[str], dict]:
    errors: list[str] = []
    warnings: list[str] = []
    blocks = parse_blocks(prompt)
    chars = len(prompt)

    if not blocks:
        errors.append("找不到 [mm:ss–mm:ss] 时间块（示例格式：[00:00–00:04] 镜头与动作）。")
    else:
        for index, block in enumerate(blocks, start=1):
            start, end = block["start"], block["end"]
            where = f"第 {index} 块（原文第 {block['line']} 行，{fmt_time(start)}–{fmt_time(end)}）"
            if block["invalid_seconds"]:
                errors.append(f"{where} 的秒数超过 59，时间码请写成 [mm:ss–mm:ss]。")
            if end <= start:
                errors.append(f"{where} 时长不为正，结束时间必须晚于开始时间。")
            if meaningful_length(block["body"]) == 0:
                errors.append(f"{where} 没有正文，请补上镜头、动作、声音或结束状态。")
            if index == 1 and start != 0:
                errors.append(f"首块必须从 00:00 开始，当前首块起点是 {fmt_time(start)}。")
            elif index > 1:
                previous = blocks[index - 2]
                if start != previous["end"]:
                    kind = "空闲断档" if start > previous["end"] else "时间重叠或倒序"
                    errors.append(
                        f"{where} 与上一块结束时间 {fmt_time(previous['end'])} 不连续（{kind}）。"
                    )
        if blocks[0]["start"] == 0 and blocks[-1]["end"] != 45:
            errors.append(
                f"时间线必须结束于 00:45，当前末块结束时间是 {fmt_time(blocks[-1]['end'])}。"
            )
        for index, block in enumerate(blocks, start=1):
            duration = block["end"] - block["start"]
            if duration >= ACTION_LONG_SECONDS and ACTION_HINT_RE.search(block["body"]):
                warnings.append(
                    f"第 {index} 块（{fmt_time(block['start'])}–{fmt_time(block['end'])}，"
                    f"{duration} 秒）含动作描写，块偏长。若是打斗／追逐的爆发镜头，"
                    "请确认没有把多招、闪避或受击塞进同一块；通常拆成 1–3 秒一块、"
                    "一块一个动作目标。若这是刻意的对峙、蓄势或慢动作，可保留。"
                )

    if not DURATION_RE.search(prompt):
        errors.append("正文里没有声明总时长“45 秒”；请在全片总述中明确写出。")

    placeholder_hits: list[str] = []
    for pattern in PLACEHOLDER_RES:
        for match in pattern.finditer(prompt):
            snippet = match.group(0).strip().replace("\n", " ")
            if snippet not in placeholder_hits:
                placeholder_hits.append(snippet)
    if placeholder_hits:
        shown = "、".join(repr(item) for item in placeholder_hits[:8])
        more = f" 等共 {len(placeholder_hits)} 处" if len(placeholder_hits) > 8 else ""
        errors.append(f"发现疑似未替换占位或待办：{shown}{more}。")

    english = sum(1 for char in prompt if ord(char) < 128)
    non_english = chars - english
    # Approximation of the documented API formula: E/52000 + N/22000 <= 1.
    api_ratio = english / API_ENGLISH_LIMIT + non_english / API_NON_ENGLISH_LIMIT
    if api_ratio > 1:
        errors.append(
            f"按可灵 API 近似长度公式超出上限：英文类 {english}，非英文类 {non_english}，"
            f"占比 {api_ratio:.1%}。请压缩或确认入口的实际上限。"
        )
    elif api_ratio >= 0.8:
        warnings.append(f"按可灵 API 近似长度公式已占上限 {api_ratio:.1%}，仍可提交但建议确认必要信息。")

    if chars < 1000:
        warnings.append(
            f"正文仅 {chars} 个字符，可能偏短；确认 45 秒里每个阶段的动作、镜头与声音都够具体。"
        )
    elif chars > 3500:
        warnings.append(
            f"正文 {chars} 个字符，高于常见建议区间；检查是否有重复锚点或不改变画面的形容句可删。"
        )

    coverage = 0
    if blocks and blocks[0]["start"] == 0 and blocks[-1]["end"] == 45:
        coverage = 45
    stats = {
        "chars": chars,
        "blocks": len(blocks),
        "durations": [block["end"] - block["start"] for block in blocks],
        "english": english,
        "non_english": non_english,
        "api_ratio": api_ratio,
        "coverage": coverage,
    }
    return errors, warnings, stats


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(
        description="检查可灵 4.5 Preview 的 45 秒视频提示词格式与 API 近似长度上限。"
    )
    parser.add_argument("path", help="UTF-8 提示词文本或 Markdown 文件；用 - 从标准输入读取")
    parser.add_argument("--raw", action="store_true", help="不提取代码块，按整个文件检查")
    args = parser.parse_args(argv)

    try:
        if args.path == "-":
            text = sys.stdin.buffer.read().decode("utf-8-sig")
            label = "标准输入"
        else:
            path = Path(args.path)
            if not path.is_file():
                print(f"[FAIL] 输入不是可读文件：{path}")
                return 2
            text = path.read_text(encoding="utf-8-sig")
            label = str(path)
    except (OSError, UnicodeError) as exc:
        print(f"[FAIL] 无法读取输入：{exc}")
        return 2

    prompt, source = extract_prompt(text, raw=args.raw)
    errors, warnings, stats = check(prompt)

    print(f"输入：{label}")
    print(f"提取：{source}")
    print(f"统计：{stats['chars']} 字符；{stats['blocks']} 个时间块；覆盖 {stats['coverage']} 秒")
    if stats["durations"]:
        rhythm = "/".join(str(seconds) for seconds in stats["durations"])
        print(f"节奏：各块 {rhythm} 秒（块数不限；快动作按镜头拆短，不按固定段数凑）")
    print(
        f"长度：英文类 {stats['english']}，非英文类 {stats['non_english']}，"
        f"API 近似占比 {stats['api_ratio']:.2%}"
    )
    for item in errors:
        print(f"[FAIL] {item}")
    for item in warnings:
        print(f"[WARN] {item}")
    if errors:
        print(f"结果：未通过（{len(errors)} 个错误，{len(warnings)} 个警告）")
        return 1
    print("[OK] 时间码连续且覆盖 0–45 秒；已声明 45 秒；未见未替换占位；未超 API 近似长度上限。")
    print(f"结果：通过（0 个错误，{len(warnings)} 个警告）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
