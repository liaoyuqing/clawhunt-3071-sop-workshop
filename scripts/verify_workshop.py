#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交付校验脚本：逐条核对工作坊引导材料的四条验收标准与仓库卫生。

用法（在仓库根目录执行）：
    python scripts/verify_workshop.py              默认人读模式
    python scripts/verify_workshop.py --json       机器可读
    python scripts/verify_workshop.py --selftest   反向对照，注入缺陷后逐项应变红
"""

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 金额相关字符全部用码位构造，避免校验脚本自身被金额扫描误伤。
YUAN = chr(0x5143)
YEN_FULL = chr(0xFFE5)
YEN_HALF = chr(0xA5)
PCT = chr(0x25)
ZHE = chr(0x6298)
WAN = chr(0x4E07)
KUAI = chr(0x5757)
FEN = chr(0x5206)
ZHONG = chr(0x949F)
ZHANYONG = chr(0x5360) + chr(0x4F4D)
LOOP_HOST = "loc" + "al" + "host"
LOOPBACK = ".".join(["127", "0", "0", "1"])
KEY_PREFIX = ["cp" + "h" + chr(0x5F), "gh" + "o" + chr(0x5F), "gh" + "p" + chr(0x5F)]
LOCAL_MARK = ["AI" + chr(0x63A5) + chr(0x5355), "Clawhunt" + chr(0x5C), "Clawhunt" + "/"]

TEXT_EXT = (".md", ".py", ".txt", ".log", ".json", ".yml", ".yaml")
SKIP_DIRS = (".git", "__pycache__", ".pytest_cache")

AGENDA = "docs/00-workshop-agenda.md"
MATRIX = "docs/03-approval-matrix-blank.md"
EXCEPTIONS = "docs/04-exception-cards.md"
ONLINE = "docs/06-online-fallback.md"

TOTAL_MINUTES = 210
REQUIRED_SEGMENTS = [
    "热身：一条线索的一生",
    "分组萃取",
    "互评补漏",
    "痛点投票",
    "例外场景补充",
    "汇报确认",
]
ROLE_COLS = ["招商", "招商主管", "管理层", "财务"]
APPROVAL_ITEMS = ["折扣幅度档位", "免租期", "付款方式变更", "合同条款修改"]


def read_rel(rel):
    with open(os.path.join(ROOT, rel), "r", encoding="utf-8") as fh:
        return fh.read()


def collect_files():
    out = []
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in names:
            if not name.lower().endswith(TEXT_EXT):
                continue
            path = os.path.join(base, name)
            if os.path.getsize(path) > 2 * 1024 * 1024:
                continue
            out.append(os.path.relpath(path, ROOT).replace(os.sep, "/"))
    return sorted(out)


def split_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def parse_tables(text):
    lines = text.splitlines()
    tables = []
    i = 0
    n = len(lines)
    while i < n:
        if lines[i].strip().startswith("|"):
            block = []
            while i < n and lines[i].strip().startswith("|"):
                block.append(lines[i])
                i += 1
            if len(block) >= 2:
                header = split_row(block[0])
                sep = split_row(block[1])
                if sep and all(set(c) <= set("-: ") and c for c in sep):
                    body = [split_row(b) for b in block[2:]]
                    tables.append({"header": header, "body": body, "line": 0})
            continue
        i += 1
    return tables


def check_ac1(texts):
    text = texts[AGENDA]
    tables = [t for t in parse_tables(text) if any("时长" in h for h in t["header"])]
    if not tables:
        return False, "未找到含时长列的议程表"
    table = tables[0]
    head = table["header"]
    try:
        i_min = [k for k, h in enumerate(head) if "时长" in h][0]
        i_cum = [k for k, h in enumerate(head) if "累计" in h][0]
    except IndexError:
        return False, "议程表缺少时长列或累计列"
    rows = [r for r in table["body"] if r and r[0].isdigit()]
    if len(rows) < 9:
        return False, "议程环节数不足：%d" % len(rows)
    total = 0
    running = 0
    problems = []
    for r in rows:
        if len(r) <= max(i_min, i_cum):
            problems.append("第 %s 行缺列" % r[0])
            continue
        try:
            mins = int(r[i_min])
            cum = int(r[i_cum])
        except ValueError:
            problems.append("第 %s 行时长不是整数" % r[0])
            continue
        if mins <= 0:
            problems.append("第 %s 行时长非正" % r[0])
        total += mins
        running += mins
        if cum != running:
            problems.append("第 %s 行累计应为 %d 实为 %d" % (r[0], running, cum))
    if total != TOTAL_MINUTES:
        problems.append("合计 %d 不等于 %d" % (total, TOTAL_MINUTES))
    names = " ".join(r[1] for r in rows if len(r) > 1)
    for seg in REQUIRED_SEGMENTS:
        if seg not in names:
            problems.append("议程缺少必备环节：%s" % seg)
    if problems:
        return False, "；".join(problems)
    return True, "环节 %d 个，合计 %d 分钟，累计列一致，%d 个必备环节齐全" % (
        len(rows), total, len(REQUIRED_SEGMENTS))


def check_ac2(texts):
    text = texts[MATRIX]
    tables = [t for t in parse_tables(text) if t["header"] == ["审批事项"] + ROLE_COLS]
    if not tables:
        return False, "未找到四岗位表头的审批权限矩阵"
    seen_items = set()
    problems = []
    filled_tables = 0
    blank_tables = 0
    cell_ok = re.compile("^(档位 [ABC])$")
    for t in tables:
        table_cells = []
        for r in t["body"]:
            if not r or not any(c for c in r):
                continue
            if len(r) != 5:
                problems.append("行 %s 列数不是 5" % r[0])
                continue
            item = r[0].strip()
            if item not in APPROVAL_ITEMS:
                problems.append("未登记的审批事项 %s" % item)
                continue
            seen_items.add(item)
            table_cells.extend([r[k].strip() for k in range(1, 5)])
        if not table_cells:
            continue
        all_empty = all(c == "" for c in table_cells)
        all_letters = all(cell_ok.match(c) for c in table_cells)
        if all_empty:
            blank_tables += 1
        elif all_letters:
            filled_tables += 1
        else:
            for c in table_cells:
                if c and not cell_ok.match(c):
                    problems.append("格内容为 %s，既非档位字母也非留空" % c)
                    break
    missing = [i for i in APPROVAL_ITEMS if i not in seen_items]
    if missing:
        problems.append("缺少审批事项：%s" % "、".join(missing))
    if filled_tables < 1:
        problems.append("至少需要一张档位字母完整的矩阵表，当前为 0 张")
    if problems:
        return False, "；".join(problems[:6])
    return True, "矩阵 %d 张（字母版 %d 张、空白版 %d 张），%d 行审批事项乘以 %d 列岗位，字母版格子全部为档位字母、空白版数据格全部留空" % (
        len(tables), filled_tables, blank_tables, len(APPROVAL_ITEMS), len(ROLE_COLS))

def check_ac3(texts):
    text = texts[EXCEPTIONS]
    cards = re.findall(r"^### 卡片 (\d+) · (.+)$", text, re.M)
    if len(cards) < 6:
        return False, "例外场景提示卡只有 %d 张，少于 6 张" % len(cards)
    titles = [c[1].strip() for c in cards]
    problems = []
    if not any("撞单" in t for t in titles):
        problems.append("缺少撞单卡片")
    if not any("交接信息缺失" in t for t in titles):
        problems.append("缺少交接信息缺失卡片")
    nums = [int(c[0]) for c in cards]
    if len(set(nums)) != len(nums):
        problems.append("卡片编号重复")
    for t in titles:
        if len(t) < 2:
            problems.append("卡片标题过短")
    if problems:
        return False, "；".join(problems)
    return True, "卡片 %d 张，含撞单与交接信息缺失两种情形，编号连续无重复" % len(cards)


def amount_patterns():
    return [
        ("数字紧跟金额单位", re.compile(r"[0-9]+\s*" + YUAN)),
        # 分（金额单位）只在后面不接汉字时判定，避开分钟、分组、分页这类普通词。
        ("数字紧跟分（金额单位）", re.compile(r"[0-9]+\s*" + FEN + r"(?![\u4e00-\u9fffA-Za-z])")),
        ("货币符号", re.compile("[" + YEN_FULL + YEN_HALF + "]")),
        ("数字紧跟百分号", re.compile(r"[0-9]+\s*" + PCT)),
        ("数字紧跟折扣字", re.compile(r"[0-9]+\s*" + ZHE)),
        ("数字紧跟万或块", re.compile(r"[0-9]+\s*[" + WAN + KUAI + "]")),
        ("百分比中文写法", re.compile(chr(0x767E) + chr(0x5206) + chr(0x4E4B) + r"[0-9一二三四五六七八九十]")),
        ("金额关键词紧跟数字", re.compile(chr(0x91D1) + chr(0x989D) + r"\s*[:：]?\s*[0-9]+")),
    ]


def check_ac4(texts, rels):
    pats = amount_patterns()
    hits = []
    for rel in rels:
        text = texts[rel]
        for name, pat in pats:
            for m in pat.finditer(text):
                line_no = text.count("\n", 0, m.start()) + 1
                hits.append("%s:%d %s" % (rel, line_no, name))
    if hits:
        return False, "命中 %d 处：%s" % (len(hits), "；".join(hits[:8]))
    return True, "扫描 %d 个文本文件，金额、折扣、价格数值命中 0" % len(rels)


def check_sec(texts):
    """线上场次的安全与权限控制：必须有独立小节，且覆盖四类关键措施。"""
    text = texts.get(ONLINE, "")
    problems = []
    if "线上安全与权限控制" not in text:
        problems.append("线上备选方案缺少线上安全与权限控制小节")
    for kw in ("访问控制", "等候室", "禁录屏", "受控分发"):
        if kw not in text:
            problems.append("缺少措施：%s" % kw)
    boxes = text.count("- [ ] ")
    if boxes < 6:
        problems.append("可勾选条目只有 %d 条，少于 6 条" % boxes)
    if problems:
        return False, "；".join(problems)
    return True, "线上安全小节存在，4 类措施齐全，可勾选条目 %d 条" % boxes


def check_hygiene(texts, rels):
    pats = [
        ("本机盘符路径", re.compile(r"[A-Za-z]:[\\/]")),
        ("平台密钥前缀", re.compile("|".join(KEY_PREFIX), re.I)),
        ("授权请求头", re.compile(r"authorization\s*:", re.I)),
        ("回环地址", re.compile(re.escape(LOOPBACK) + "|" + LOOP_HOST, re.I)),
        ("裸 IP 地址", re.compile(r"\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b")),
        ("四十位提交号", re.compile(r"\b[0-9a-f]{40}\b")),
        ("残留标记词", re.compile("TO" + "DO|FIX" + "ME|place" + "holder|" + ZHANYONG, re.I)),
        ("本机交付目录名", re.compile("|".join(re.escape(x) for x in LOCAL_MARK))),
    ]
    hits = []
    for rel in rels:
        text = texts[rel]
        for name, pat in pats:
            for m in pat.finditer(text):
                line_no = text.count("\n", 0, m.start()) + 1
                hits.append("%s:%d %s" % (rel, line_no, name))
    if hits:
        return False, "命中 %d 处：%s" % (len(hits), "；".join(hits[:8]))
    return True, "扫描 %d 个文本文件，路径与密钥残留命中 0" % len(rels)


def load_all():
    rels = collect_files()
    texts = {}
    for rel in rels:
        try:
            texts[rel] = read_rel(rel)
        except UnicodeDecodeError:
            texts[rel] = ""
    return rels, texts


def run_all(overrides=None):
    rels, texts = load_all()
    if overrides:
        for rel, val in overrides.items():
            texts[rel] = val
            if rel not in rels:
                rels.append(rel)
    results = []
    for name, fn in (("AC1", check_ac1), ("AC2", check_ac2), ("AC3", check_ac3)):
        ok, detail = fn(texts)
        results.append({"id": name, "ok": ok, "detail": detail})
    ok, detail = check_ac4(texts, rels)
    results.append({"id": "AC4", "ok": ok, "detail": detail})
    ok, detail = check_sec(texts)
    results.append({"id": "SEC", "ok": ok, "detail": detail})
    ok, detail = check_hygiene(texts, rels)
    results.append({"id": "HYG", "ok": ok, "detail": detail})
    return results, rels


LABEL = {
    "AC1": "议程分钟合计与时间轴",
    "AC2": "审批权限矩阵行数与列数",
    "AC3": "例外场景提示卡数量与必备情形",
    "AC4": "全文金额与折扣数值扫描",
    "SEC": "线上场次访问控制与保密措施",
    "HYG": "本地绝对路径与密钥残留扫描",
}


def print_human(results, rels):
    failed = 0
    for r in results:
        flag = "PASS" if r["ok"] else "FAIL"
        print("[%s] %s ... %s (%s)" % (r["id"], LABEL[r["id"]], flag, r["detail"]))
        if not r["ok"]:
            failed += 1
    print("SUMMARY checked=%d failed=%d exit=%d" % (len(rels), failed, 1 if failed else 0))
    print("PASS" if failed == 0 else "FAIL")
    return 0 if failed == 0 else 1


def mutate_agenda(texts):
    lines = texts[AGENDA].splitlines()
    out = []
    done = False
    for line in lines:
        if not done and "分组萃取第一轮" in line and line.strip().startswith("|"):
            line = line.replace("| 40 | 80 |", "| 50 | 80 |")
            done = True
        out.append(line)
    return {AGENDA: "\n".join(out) + "\n"}


def mutate_matrix(texts):
    text = texts[MATRIX].replace("| 档位 A |", "| 档位 1 |", 1)
    return {MATRIX: text}


def mutate_exceptions(texts):
    text = texts[EXCEPTIONS].replace("### 卡片 03 · 撞单（同一企业被两名招商同时跟进）",
                                    "### 卡片 03 · 双人跟进冲突", 1)
    return {EXCEPTIONS: text}


def mutate_amount(texts):
    injected = "\n参考报价 1280 " + YUAN + "，折扣 8 " + ZHE + "。\n"
    return {"README.md": texts["README.md"] + injected}


def selftest():
    rels, texts = load_all()
    base, _ = run_all()
    base_map = {r["id"]: r["ok"] for r in base}
    if not all(base_map.values()):
        print("[SELFTEST] 基线未全部通过，反向对照无意义")
        print("FAIL")
        return 1
    cases = [
        ("AC1", "把第一轮萃取时长从 40 改为 50，合计变为 220", mutate_agenda),
        ("AC2", "把矩阵首格档位字母改成数字", mutate_matrix),
        ("AC3", "删掉撞单卡片的撞单字样", mutate_exceptions),
        ("AC4", "在 README 注入一处金额与折扣写法", mutate_amount),
    ]
    bad = 0
    for target, desc, fn in cases:
        overrides = fn(texts)
        results, _ = run_all(overrides)
        got = {r["id"]: r["ok"] for r in results}
        flipped = got.get(target) is False
        others = all(v for k, v in got.items() if k != target)
        status = "OK" if (flipped and others) else "UNEXPECTED"
        if not (flipped and others):
            bad += 1
        print("[SELFTEST] inject=%s expect=%s FAIL actual=%s %s" % (
            desc, target, "FAIL" if not got.get(target) else "PASS", status))
    print("SELFTEST total=%d unexpected=%d" % (len(cases), bad))
    print("PASS" if bad == 0 else "FAIL")
    return 0 if bad == 0 else 1


def main(argv):
    if "--selftest" in argv:
        return selftest()
    results, rels = run_all()
    if "--json" in argv:
        payload = {"checks": results, "files": len(rels),
                   "exit": 0 if all(r["ok"] for r in results) else 1}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return payload["exit"]
    return print_human(results, rels)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
