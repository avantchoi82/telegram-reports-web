"""Publish allowlisted scheduler-report artifacts to this GitHub repo.

Sources (all already produced by existing scheduled Telegram senders):
* US theme index  - usstock/reports/theme_index/<run>/charts/*.png
* FRED            - credit-crunch report md/pdf, liquidity dashboard png
* KOFIA           - latest image under kofia/{output,downloads}
* Memory prices   - memory/data/dramexchange_prices.png (+ csv tail stats)

Deliberately excluded: KIS balance/performance messages and every other
artifact.  Only the exact files collected below are copied (never whole
report directories), text artifacts are scanned for forbidden patterns
before committing, and only the latest US-theme runs are retained so the
git history stays small.  Originals remain in their source projects.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "publisher" / "config.json"
CONTENT = ROOT / "content"
LOG_PATH = ROOT / "publisher" / "logs" / "publish.log"
KST = timezone(timedelta(hours=9), "KST")

FORBIDDEN = [
    re.compile(r"KIS\s*잔고|\d+\s*번\s*계좌"),
    re.compile(r"계좌번호|CANO"),
    re.compile(r"평가수익률\s*[+\-]?\d"),
    re.compile(r"Best\s*10|홀드아웃\s*수익률", re.IGNORECASE),
    re.compile(r"\d{8,12}:[A-Za-z0-9_-]{30,}"),  # telegram bot token shape
    re.compile(r"-100\d{7,}"),                    # telegram group chat id
]


def log(message: str) -> None:
    line = f"[{datetime.now(KST):%Y-%m-%d %H:%M:%S}] {message}"
    print(line, flush=True)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass  # scheduler bat already redirects stdout to this file (Windows lock)


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def fmt_dt(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, KST).strftime("%Y-%m-%d %H:%M")


def collect_us_theme(cfg: dict) -> dict | None:
    base = Path(cfg["us_theme_index_dir"])
    if not base.exists():
        log("us_theme: source dir missing")
        return None
    runs = []
    for run_dir in sorted(base.iterdir(), reverse=True):
        if not run_dir.is_dir():
            continue
        charts = sorted((run_dir / "charts").glob("*.png")) if (run_dir / "charts").exists() else []
        summary = run_dir / "summary.json"
        if len(charts) >= 4 and summary.exists():
            runs.append((run_dir, charts, summary))
    if not runs:
        log("us_theme: no complete run found")
        return None
    dest_root = CONTENT / "us-theme"
    dest_root.mkdir(parents=True, exist_ok=True)
    meta = None
    for run_dir, charts, summary in runs[: int(cfg.get("us_theme_retain_runs", 2))]:
        dest = dest_root / run_dir.name
        dest.mkdir(parents=True, exist_ok=True)
        for chart in charts:
            shutil.copy2(chart, dest / chart.name)
        if meta is None:
            data = json.loads(summary.read_text(encoding="utf-8"))
            meta = {
                "run": run_dir.name,
                "generated_at": data.get("generated_at", ""),
                "themes": data.get("themes", {}),
                "charts": [c.name for c in charts],
            }
    # prune older retained runs from the working tree
    for run_dir, _, _ in runs[int(cfg.get("us_theme_retain_runs", 2)):]:
        stale = dest_root / run_dir.name
        if stale.exists():
            shutil.rmtree(stale)
    log(f"us_theme: latest run {meta['run'] if meta else '?'}")
    return meta


def collect_fred(cfg: dict) -> dict:
    dest = CONTENT / "fred"
    dest.mkdir(parents=True, exist_ok=True)
    info: dict = {}
    md_src = Path(cfg["fred_credit_crunch_md"])
    pdf_src = Path(cfg["fred_credit_crunch_pdf"])
    if md_src.exists():
        shutil.copy2(md_src, dest / "credit_crunch_report.md")
        info["credit_crunch_md"] = fmt_dt(md_src)
    if pdf_src.exists():
        shutil.copy2(pdf_src, dest / "credit_crunch_report.pdf")
        info["credit_crunch_pdf"] = fmt_dt(pdf_src)
    png_src = Path(cfg["fred_liquidity_dashboard_png"])
    if png_src.exists():
        shutil.copy2(png_src, dest / "liquidity_dashboard.png")
        info["liquidity_dashboard"] = fmt_dt(png_src)
    log(f"fred: {info}")
    return info


def collect_kofia(cfg: dict) -> dict | None:
    candidates: list[Path] = []
    for raw in cfg["kofia_search_dirs"]:
        directory = Path(raw)
        if not directory.exists():
            continue
        candidates += [p for p in directory.rglob("*") if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}]
    if not candidates:
        log("kofia: no image found")
        return None
    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    dest = CONTENT / "kofia"
    dest.mkdir(parents=True, exist_ok=True)
    dest_name = "kofia_latest" + latest.suffix.lower()
    shutil.copy2(latest, dest / dest_name)
    info = {"file": latest.name, "mtime": fmt_dt(latest), "dest": dest_name}
    log(f"kofia: {info}")
    return info


def collect_memory(cfg: dict) -> dict | None:
    png_src = Path(cfg["memory_chart_png"])
    if not png_src.exists():
        log("memory: chart missing")
        return None
    dest = CONTENT / "memory"
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(png_src, dest / "memory_prices.png")
    info: dict = {"mtime": fmt_dt(png_src)}
    csv_src = Path(cfg.get("memory_prices_csv", ""))
    if csv_src.exists():
        try:
            with csv_src.open("r", newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.DictReader(handle))
            if rows:
                last_capture = rows[-1].get("captured_at", "")
                info["captured_at"] = last_capture
                info["rows_total"] = len(rows)
                same = [r for r in rows if r.get("captured_at") == last_capture]
                info["sections"] = sorted({r.get("section", "") for r in same if r.get("section")})
                info["items_latest"] = len(same)
        except Exception as exc:  # noqa: BLE001
            log(f"memory: csv stats failed: {exc}")
    log(f"memory: {info}")
    return info


def scan_forbidden(paths: list[Path]) -> list[str]:
    hits: list[str] = []
    for path in paths:
        if path.suffix.lower() not in {".md", ".html", ".json", ".txt", ".csv"}:
            continue
        try:
            text = path.read_text(encoding="utf-8-sig", errors="ignore")
        except OSError:
            continue
        for pattern in FORBIDDEN:
            if pattern.search(text):
                hits.append(f"{path.relative_to(ROOT)}: {pattern.pattern[:40]}")
    return hits


THEME_TITLES = {
    "security": "보안", "ai_bio": "AI생물학 연구자동화", "rare_critical": "희토류 및 핵심광물",
    "robot": "로봇", "space": "우주", "defense": "국방",
}


def generate_readme(us_theme: dict | None, fred: dict, kofia: dict | None, memory: dict | None) -> Path:
    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    lines = [
        "# 텔레그램 스케줄러 리포트 웹 아카이브 (비공개)",
        "",
        f"- 최종 발행: {now}",
        "- 범위: 미국 테마 지수 · FRED · KOFIA · 메모리가격 (DRAMeXchange)",
        "- 제외: KIS 계좌현황 및 성과 관련 메시지 일체",
        "- 본 리포지토리는 최신본 위주로 유지합니다. 원본 산출물은 각 프로젝트 `reports/`·`outputs/`에 그대로 남아 있습니다.",
        "",
        "## 미국 테마 지수 (최근 50거래일)",
        "",
    ]
    if us_theme:
        run = us_theme["run"]
        lines.append(f"- 실행: {run} / 생성: {us_theme.get('generated_at', '')}")
        for name in us_theme["charts"]:
            key = name.removeprefix("theme_").removesuffix("_50d.png")
            title = THEME_TITLES.get(key, key)
            theme_meta = us_theme["themes"].get(key, {})
            ret = theme_meta.get("total_return_pct")
            extra = f" ({theme_meta.get('start', '')}~{theme_meta.get('end', '')}, {ret:+.2f}%)" if isinstance(ret, (int, float)) else ""
            lines.append(f"### {title}{extra}")
            lines.append(f"![{title}](content/us-theme/{run}/{name})")
            lines.append("")
    else:
        lines += ["_산출물 없음_", ""]

    lines += ["## FRED", ""]
    if fred.get("credit_crunch_md"):
        lines.append(f"- 신용경색 리스크 보고서 (갱신 {fred['credit_crunch_md']}): [Markdown](content/fred/credit_crunch_report.md) · [PDF](content/fred/credit_crunch_report.pdf)")
    if fred.get("liquidity_dashboard"):
        lines.append(f"- 유동성 대시보드 (파일 기준 {fred['liquidity_dashboard']}):")
        lines.append("![FRED liquidity dashboard](content/fred/liquidity_dashboard.png)")
    lines.append("")

    lines += ["## KOFIA", ""]
    if kofia:
        lines.append(f"- 최신 이미지: `{kofia['file']}` (기준 {kofia['mtime']})")
        lines.append(f"![KOFIA latest](content/kofia/{kofia['dest']})")
    else:
        lines.append("_산출물 없음_")
    lines.append("")

    lines += ["## 메모리가격 (DRAMeXchange)", ""]
    if memory:
        lines.append(f"- 차트 기준: {memory.get('mtime', '')} / 크롤: {memory.get('captured_at', '')} / 섹션: {', '.join(memory.get('sections', []))}")
        lines.append("![Memory prices](content/memory/memory_prices.png)")
    else:
        lines.append("_산출물 없음_")
    lines.append("")
    path = ROOT / "README.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def generate_index_html(readme: Path) -> Path:
    docs = ROOT / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    body = []
    for line in readme.read_text(encoding="utf-8").splitlines():
        if line.startswith("!["):
            m = re.match(r"!\[([^\]]*)\]\(([^)]+)\)", line)
            if m:
                body.append(f'<p><img alt="{m.group(1)}" src="../{m.group(2)}" style="max-width:100%"></p>')
        elif line.startswith("#"):
            level = len(line) - len(line.lstrip("#"))
            text = line.lstrip("# ").strip()
            body.append(f"<h{min(level + 1, 6)}>{text}</h{min(level + 1, 6)}>")
        elif line.strip():
            text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="../\2">\1</a>', line)
            body.append(f"<p>{text}</p>")
    html = (
        "<!DOCTYPE html>\n<html lang=\"ko\"><head><meta charset=\"utf-8\">"
        "<title>텔레그램 스케줄러 리포트</title></head><body style=\"font-family:sans-serif;max-width:1100px;margin:auto;padding:16px\">\n"
        + "\n".join(body)
        + "\n</body></html>\n"
    )
    path = docs / "index.html"
    path.write_text(html, encoding="utf-8")
    return path


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=300,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="collect + generate only, no commit/push")
    parser.add_argument("--no-push", action="store_true", help="commit locally, do not push")
    args = parser.parse_args()

    cfg = load_config()
    us_theme = collect_us_theme(cfg)
    fred = collect_fred(cfg)
    kofia = collect_kofia(cfg)
    memory = collect_memory(cfg)

    readme = generate_readme(us_theme, fred, kofia, memory)
    index_html = generate_index_html(readme)

    # safety scan over everything that would be committed (text files)
    staged_candidates = [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts]
    hits = scan_forbidden(staged_candidates)
    if hits:
        log(f"ABORT forbidden pattern found: {hits[:10]}")
        return 2
    log("forbidden-pattern scan: clean")

    if args.dry_run:
        log("dry-run: no commit/push")
        return 0

    status = git("status", "--porcelain")
    if not status.stdout.strip():
        log("no changes to publish")
        return 0
    git("add", "-A")
    stamp = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    committed = git("commit", "-m", f"reports: {stamp} update (us-theme/fred/kofia/memory)")
    if committed.returncode != 0:
        log(f"git commit failed: {committed.stdout[-500:]} {committed.stderr[-500:]}")
        return 1
    log(f"committed: reports {stamp}")
    if args.no_push:
        log("no-push: local commit only")
        return 0
    pushed = git("push", "origin", "main")
    if pushed.returncode != 0:
        log(f"git push failed: {pushed.stdout[-500:]} {pushed.stderr[-500:]}")
        return 1
    log("pushed to origin main")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
