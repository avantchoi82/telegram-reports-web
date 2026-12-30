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
CONTENT = ROOT / "docs" / "content"  # inside docs/ so GitHub Pages can serve images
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
            lines.append(f"![{title}](docs/content/us-theme/{run}/{name})")
            lines.append("")
    else:
        lines += ["_산출물 없음_", ""]

    lines += ["## FRED", ""]
    if fred.get("credit_crunch_md"):
        lines.append(f"- 신용경색 리스크 보고서 (갱신 {fred['credit_crunch_md']}): [Markdown](docs/content/fred/credit_crunch_report.md) · [PDF](docs/content/fred/credit_crunch_report.pdf)")
    if fred.get("liquidity_dashboard"):
        lines.append(f"- 유동성 대시보드 (파일 기준 {fred['liquidity_dashboard']}):")
        lines.append("![FRED liquidity dashboard](docs/content/fred/liquidity_dashboard.png)")
    lines.append("")

    lines += ["## KOFIA", ""]
    if kofia:
        lines.append(f"- 최신 이미지: `{kofia['file']}` (기준 {kofia['mtime']})")
        lines.append(f"![KOFIA latest](docs/content/kofia/{kofia['dest']})")
    else:
        lines.append("_산출물 없음_")
    lines.append("")

    lines += ["## 메모리가격 (DRAMeXchange)", ""]
    if memory:
        lines.append(f"- 차트 기준: {memory.get('mtime', '')} / 크롤: {memory.get('captured_at', '')} / 섹션: {', '.join(memory.get('sections', []))}")
        lines.append("![Memory prices](docs/content/memory/memory_prices.png)")
    else:
        lines.append("_산출물 없음_")
    lines.append("")
    path = ROOT / "README.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _esc(text: str) -> str:
    import html as _html

    return _html.escape(str(text), quote=True)


def _md_inline(text: str) -> str:
    out = _esc(text)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    return out


def md_to_html(md_text: str) -> str:
    """Minimal Markdown -> HTML for the FRED credit-crunch report shape."""
    lines = md_text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            level = min(len(heading.group(1)) + 1, 5)
            out.append(f"<h{level}>{_md_inline(heading.group(2))}</h{level}>")
            i += 1
            continue
        if stripped == "---":
            out.append("<hr>")
            i += 1
            continue
        if stripped.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells):
                    rows.append(cells)
                i += 1
            if rows:
                out.append("<table>")
                out.append("<thead><tr>" + "".join(f"<th>{_md_inline(c)}</th>" for c in rows[0]) + "</tr></thead>")
                out.append("<tbody>")
                for row in rows[1:]:
                    out.append("<tr>" + "".join(f"<td>{_md_inline(c)}</td>" for c in row) + "</tr>")
                out.append("</tbody></table>")
            continue
        if stripped.startswith(">"):
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip().lstrip(">").strip())
                i += 1
            out.append(f"<blockquote>{_md_inline(' '.join(quote))}</blockquote>")
            continue
        if stripped.startswith("- "):
            out.append("<ul>")
            while i < len(lines) and lines[i].strip().startswith("- "):
                out.append(f"<li>{_md_inline(lines[i].strip()[2:])}</li>")
                i += 1
            out.append("</ul>")
            continue
        out.append(f"<p>{_md_inline(stripped)}</p>")
        i += 1
    return "\n".join(out)


def _badge(ret: object) -> str:
    if isinstance(ret, (int, float)):
        cls = "pos" if ret >= 0 else "neg"
        return f'<span class="badge {cls}">{ret:+.2f}%</span>'
    return '<span class="badge warn">-</span>'


def _sidebar_html(now_str: str) -> str:
    theme_links = "\n".join(
        f'      <a class="sub" href="us-theme.html#{key}">{title}</a>'
        for key, title in THEME_TITLES.items()
    )
    return f"""<aside class="sidebar" id="sidebar">
  <div class="brand"><div class="brand-mark">R</div><div><strong>Reports</strong><span>텔레그램 스케줄러 아카이브</span></div></div>
  <nav>
    <a class="nav-home" href="index.html">대시보드</a>
    <div class="nav-group">미국 테마 지수</div>
    <a href="us-theme.html">전체 차트</a>
{theme_links}
    <div class="nav-group">FRED</div>
    <a class="sub" href="fred.html#credit-crunch">신용경색 리포트</a>
    <a class="sub" href="fred.html#liquidity">유동성 대시보드</a>
    <div class="nav-group">시장 지표</div>
    <a href="kofia.html">KOFIA</a>
    <a href="memory.html">메모리가격</a>
  </nav>
  <div class="sidebar-foot">비공개 리포지토리<br><a href="https://github.com/avantchoi82/telegram-reports-web">avantchoi82/telegram-reports-web</a><br>최종 발행 {now_str}</div>
</aside>"""


def _page_shell(title: str, subtitle: str, body: str, now_str: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} · Reports</title>
<link rel="stylesheet" href="assets/site.css">
</head>
<body>
<button class="menu-btn" id="menuBtn" aria-label="메뉴 열기">☰</button>
{_sidebar_html(now_str)}
<main class="main">
  <header class="topbar"><h1>{_esc(title)}</h1><span class="muted">{_esc(subtitle)}</span></header>
{body}
  <footer class="site-foot">출처: 각 프로젝트 스케줄러 산출물 자동 발행 · KIS 계좌현황 및 성과 관련 메시지 제외 · 원본은 각 프로젝트 폴더에 보관</footer>
</main>
<script src="assets/site.js"></script>
</body>
</html>
"""


def generate_site(us_theme: dict | None, fred: dict, kofia: dict | None, memory: dict | None) -> list[Path]:
    docs = ROOT / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    written: list[Path] = []

    def write_page(filename: str, title: str, subtitle: str, body: str) -> None:
        path = docs / filename
        path.write_text(_page_shell(title, subtitle, body, now_str), encoding="utf-8")
        written.append(path)

    # ---- shared fragments -------------------------------------------------
    theme_rows = ""
    theme_sections = ""
    theme_end = ""
    if us_theme:
        run = us_theme["run"]
        rows = []
        sections = []
        for name in us_theme["charts"]:
            key = name.removeprefix("theme_").removesuffix("_50d.png")
            title = THEME_TITLES.get(key, key)
            meta = us_theme["themes"].get(key, {})
            theme_end = meta.get("end", theme_end)
            period = f"{meta.get('start', '')}~{meta.get('end', '')}"
            rows.append(
                f'<tr><td><a href="us-theme.html#{key}">{_esc(title)}</a></td>'
                f'<td class="muted">{_esc(period)}</td><td>{_badge(meta.get("total_return_pct"))}</td></tr>'
            )
            sections.append(
                f'<section class="card" id="{key}"><div class="card-head"><h2>{_esc(title)} 지수</h2>{_badge(meta.get("total_return_pct"))}</div>'
                f'<p class="muted small">최근 50거래일 · { _esc(period) } · 동일가중 지수(시작=100)</p>'
                f'<img class="chart-img" src="content/us-theme/{run}/{name}" alt="{_esc(title)} 50거래일 지수"></section>'
            )
        theme_rows = "\n".join(rows)
        theme_sections = "\n".join(sections)

    fred_md_text = ""
    credit_path = CONTENT / "fred" / "credit_crunch_report.md"
    if credit_path.exists():
        fred_md_text = credit_path.read_text(encoding="utf-8-sig", errors="ignore")
    risk_match = re.search(r"현재 위험도:\s*([^\n]+)", fred_md_text)
    risk_text = risk_match.group(1).replace("**", "").strip() if risk_match else ""
    summary_match = re.search(r"한줄 요약:?\*?\*?\s*([^\n]+)", fred_md_text)
    risk_summary = summary_match.group(1).replace("**", "").strip().rstrip("*") if summary_match else ""

    # ---- overview ---------------------------------------------------------
    overview_cards = []
    if us_theme:
        run = us_theme["run"]
        first_chart = next((c for c in us_theme["charts"] if "security" in c), us_theme["charts"][0])
        overview_cards.append(f"""<section class="card">
  <div class="card-head"><h3>미국 테마 지수</h3><a class="btn ghost" href="us-theme.html">전체 차트</a></div>
  <table class="data"><thead><tr><th>테마</th><th>50거래일 구간</th><th>수익률</th></tr></thead><tbody>
{theme_rows}
  </tbody></table>
  <p><img class="thumb" src="content/us-theme/{run}/{first_chart}" alt="보안 테마 50거래일 지수"></p>
</section>""")
    fred_card = f"""<section class="card">
  <div class="card-head"><h3>FRED 신용경색 리스크</h3><a class="btn ghost" href="fred.html">리포트 보기</a></div>"""
    if risk_text:
        fred_card += f'<p><span class="badge pos">현재 위험도: {_esc(risk_text)}</span></p>'
    if risk_summary:
        fred_card += f'<p class="muted">{_esc(risk_summary)}</p>'
    if fred.get("liquidity_dashboard"):
        fred_card += f'<p class="small muted">유동성 대시보드 기준 { _esc(fred["liquidity_dashboard"]) }</p><img class="thumb" src="content/fred/liquidity_dashboard.png" alt="FRED 유동성 대시보드">'
    fred_card += "</section>"
    overview_cards.append(fred_card)
    if kofia:
        overview_cards.append(f"""<section class="card">
  <div class="card-head"><h3>KOFIA 최신 지표</h3><a class="btn ghost" href="kofia.html">크게 보기</a></div>
  <p class="small muted">{_esc(kofia["file"])} · 기준 { _esc(kofia["mtime"]) }</p>
  <a class="thumb-link" href="kofia.html"><img class="thumb" src="content/kofia/{kofia['dest']}" alt="KOFIA 최신 이미지"></a>
</section>""")
    if memory:
        chips = "".join(f'<span class="chip">{_esc(s)}</span>' for s in memory.get("sections", []))
        overview_cards.append(f"""<section class="card">
  <div class="card-head"><h3>메모리가격 (DRAMeXchange)</h3><a class="btn ghost" href="memory.html">상세 보기</a></div>
  <p class="small muted">크롤 {_esc(memory.get("captured_at", ""))}</p>
  <p>{chips}</p>
  <a class="thumb-link" href="memory.html"><img class="thumb" src="content/memory/memory_prices.png" alt="메모리 가격 차트"></a>
</section>""")
    stat_chips = (
        f'<div class="stat-chip"><div class="k">최종 발행</div><div class="v">{_esc(now_str)}</div></div>'
        f'<div class="stat-chip"><div class="k">테마 지수 기준일</div><div class="v">{_esc(theme_end or "-")}</div></div>'
        f'<div class="stat-chip"><div class="k">메모리 크롤</div><div class="v">{_esc(str(memory.get("captured_at", "-"))[:19] if memory else "-")}</div></div>'
        f'<div class="stat-chip"><div class="k">KOFIA 기준</div><div class="v">{_esc(kofia["mtime"][:10] if kofia else "-")}</div></div>'
    )
    overview_body = (
        f'<div class="stat-row">{stat_chips}</div><div class="grid-wrap">'
        + "\n".join(overview_cards)
        + "</div>"
    )
    write_page("index.html", "대시보드", "스케줄러 리포트 최신 현황", overview_body)

    # ---- US theme ---------------------------------------------------------
    us_body = ""
    if us_theme:
        run = us_theme["run"]
        us_body = (
            f'<section class="card"><div class="card-head"><h2>50거래일 수익률 요약</h2>'
            f'<span class="muted small">실행 { _esc(run) } · {_esc(us_theme.get("generated_at", ""))}</span></div>'
            f'<table class="data"><thead><tr><th>테마</th><th>구간</th><th>수익률</th></tr></thead><tbody>{theme_rows}</tbody></table></section>'
            + theme_sections
        )
    else:
        us_body = '<section class="card"><p class="muted">산출물이 없습니다.</p></section>'
    write_page("us-theme.html", "미국 테마 지수", "최근 50거래일 동일가중 지수 추이", us_body)

    # ---- FRED -------------------------------------------------------------
    fred_article = md_to_html(fred_md_text) if fred_md_text else '<p class="muted">산출물이 없습니다.</p>'
    liq_note = ""
    if fred.get("liquidity_dashboard"):
        try:
            liq_dt = datetime.strptime(fred["liquidity_dashboard"], "%Y-%m-%d %H:%M")
            if (datetime.now(KST).replace(tzinfo=None) - liq_dt).days > 7:
                liq_note = ' <span class="badge warn">파일 기준 7일 이상 경과</span>'
        except ValueError:
            pass
    fred_body = f"""<section class="card" id="credit-crunch">
  <div class="card-head"><h2>신용경색 리스크 모니터링 보고서</h2><span><span class="muted small">갱신 {_esc(fred.get("credit_crunch_md", "-"))}</span> <a class="btn" href="content/fred/credit_crunch_report.pdf">PDF 원본</a></span></div>
  <div class="article">{fred_article}</div>
</section>
<section class="card" id="liquidity">
  <div class="card-head"><h2>유동성 대시보드</h2><span class="muted small">파일 기준 {_esc(fred.get("liquidity_dashboard", "-"))}{liq_note}</span></div>
  <img class="chart-img" src="content/fred/liquidity_dashboard.png" alt="FRED 유동성 대시보드">
</section>"""
    write_page("fred.html", "FRED", "미국 금융시장 유동성·신용 리스크 모니터링", fred_body)

    # ---- KOFIA ------------------------------------------------------------
    if kofia:
        kofia_body = f"""<section class="card">
  <div class="card-head"><h2>최신 지표 이미지</h2><span class="muted small">기준 {_esc(kofia["mtime"])}</span></div>
  <img class="chart-img" src="content/kofia/{kofia['dest']}" alt="KOFIA 최신 이미지">
  <table class="data"><tbody>
  <tr><td class="muted">원본 파일</td><td>{_esc(kofia["file"])}</td></tr>
  <tr><td class="muted">기준 시각</td><td>{_esc(kofia["mtime"])}</td></tr>
  </tbody></table>
</section>"""
    else:
        kofia_body = '<section class="card"><p class="muted">산출물이 없습니다.</p></section>'
    write_page("kofia.html", "KOFIA", "국내 신용·증시자금 최신 지표 이미지", kofia_body)

    # ---- Memory -----------------------------------------------------------
    if memory:
        chips = "".join(f'<span class="chip">{_esc(s)}</span>' for s in memory.get("sections", []))
        memory_body = f"""<section class="card">
  <div class="card-head"><h2>DRAMeXchange 메모리·스토리지 가격</h2><span class="muted small">크롤 {_esc(memory.get("captured_at", ""))}</span></div>
  <img class="chart-img" src="content/memory/memory_prices.png" alt="메모리 가격 차트">
  <table class="data"><tbody>
  <tr><td class="muted">차트 파일 기준</td><td>{_esc(memory.get("mtime", ""))}</td></tr>
  <tr><td class="muted">최신 캡처 시각</td><td>{_esc(memory.get("captured_at", ""))}</td></tr>
  <tr><td class="muted">누적 수집 행</td><td>{_esc(memory.get("rows_total", ""))}행 (최신 캡처 {_esc(memory.get("items_latest", ""))}개 항목)</td></tr>
  <tr><td class="muted">가격 섹션</td><td>{chips}</td></tr>
  </tbody></table>
</section>"""
    else:
        memory_body = '<section class="card"><p class="muted">산출물이 없습니다.</p></section>'
    write_page("memory.html", "메모리가격", "DRAMeXchange 스팟 가격 차트", memory_body)
    return written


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

    # one-time migration: pre-site layout kept artifacts in repo-root content/
    legacy = ROOT / "content"
    if legacy.exists():
        shutil.rmtree(legacy)
        log("removed legacy repo-root content/ (migrated to docs/content/)")

    readme = generate_readme(us_theme, fred, kofia, memory)
    pages = generate_site(us_theme, fred, kofia, memory)
    log(f"site pages generated: {[p.name for p in pages]}")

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
