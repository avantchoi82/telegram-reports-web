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


def _load_theme_catalog(cfg: dict) -> tuple[dict, dict]:
    """Load THEMES/COMPANY_INFO from usstock/theme_catalog.py (Korean names)."""
    import importlib.util

    path = Path(cfg.get("theme_catalog_path", ""))
    if not path.exists():
        return {}, {}
    spec = importlib.util.spec_from_file_location("usstock_theme_catalog", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return dict(getattr(module, "THEMES", {})), dict(getattr(module, "COMPANY_INFO", {}))


def _load_english_names(cfg: dict, tickers: list[str]) -> dict[str, str]:
    """Latest English company names from the merged US-stock parquet."""
    path = Path(cfg.get("merged_parquet_path", ""))
    if not path.exists() or not tickers:
        return {}
    try:
        import pandas as pd

        frame = pd.read_parquet(
            path, columns=["date", "ticker", "name"],
            filters=[("ticker", "in", tickers)],
        )
    except Exception as exc:  # noqa: BLE001
        log(f"us_theme: english names load failed: {exc}")
        return {}
    frame = frame.sort_values("date")
    latest = frame.drop_duplicates("ticker", keep="last")
    names = {}
    for ticker, name in zip(latest["ticker"], latest["name"]):
        cleaned = re.sub(r"\s+(Class [A-Z] )?(Common Stock|Common Shares|Ordinary Shares)\s*$", "", str(name)).strip()
        names[str(ticker)] = cleaned
    return names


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
    if meta is not None:
        themes_cat, company_info = _load_theme_catalog(cfg)
        all_tickers = sorted({t for th in themes_cat.values() for t in th.get("tickers", [])})
        english = _load_english_names(cfg, all_tickers)
        meta["catalog_tickers"] = {k: list(v.get("tickers", [])) for k, v in themes_cat.items()}
        meta["companies"] = {
            t: {
                "ko": company_info.get(t, (t, ""))[0],
                "desc": company_info.get(t, (t, ""))[1],
                "en": english.get(t, ""),
            }
            for t in all_tickers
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
    result_src = Path(cfg.get("fred_credit_crunch_result", ""))
    if result_src.exists():  # parsed for the CCRI guide tables; not copied as-is
        try:
            info["result"] = json.loads(result_src.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            log(f"fred: result json parse failed: {exc}")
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
            companies = us_theme.get("companies", {})
            cat_tickers = us_theme.get("catalog_tickers", {}).get(key, [])
            if cat_tickers:
                members = " · ".join(f"{companies.get(t, {}).get('ko', t)}({t})" for t in cat_tickers)
                lines.append(f"- 구성종목 ({len(cat_tickers)}): {members}")
            lines.append("")
    else:
        lines += ["_산출물 없음_", ""]

    lines += ["## FRED", ""]
    if fred.get("credit_crunch_md"):
        lines.append(f"- 신용경색 리스크 보고서 (갱신 {fred['credit_crunch_md']}): [Markdown](docs/content/fred/credit_crunch_report.md) · [PDF](docs/content/fred/credit_crunch_report.pdf)")
    if fred.get("liquidity_dashboard"):
        lines.append(f"- 유동성 대시보드 (파일 기준 {fred['liquidity_dashboard']}):")
        lines.append("![FRED liquidity dashboard](docs/content/fred/liquidity_dashboard.png)")
    lines.append("- 지표 해설: [CCRI 구성·해설](docs/fred.html#ccri-guide) · [패널별 해설](docs/fred.html#dashboard-guide)")
    lines.append("")

    iran_path = ROOT / "publisher" / "iran_strike_picks.json"
    if iran_path.exists():
        try:
            iran_data = json.loads(iran_path.read_text(encoding="utf-8"))
            names = " · ".join(f"{p['name']}({p['code']})" for p in iran_data.get("picks", []))
            lines += [
                "## 이란 공습 수혜 중소형주 10선",
                "",
                f"- 상세: [웹 페이지](docs/iran.html) · {names}",
                "",
            ]
        except (OSError, ValueError):
            pass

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


# Explanations mirror fred/credit_crunch_risk_report.py:calculate_metrics
# (series, weights, score ranges, thresholds) and
# fred/liquidity_dashboard.py panel formulas. Keep in sync with those files.
CCRI_GUIDE: list[dict] = [
    {
        "key": "sloos", "series": "DRTSCILM (분기)",
        "meaning": "연준 대출담당자 설문(SLOOS)에서 기업(C&I) 대출기준을 조인 은행 비율에서 완화한 은행 비율을 뺀 값. 양수일수록 은행이 대출 문턱을 높이는 중입니다.",
        "why": "은행권 신용공급의 선행지표입니다. 기준 강화가 확산되면 실제 신용축소로 1~2분기 뒤 나타날 수 있어, 경색의 가장 이른 신호 중 하나로 봅니다.",
        "score_range": "0% → 0점, 50% → 만점 20점 (선형 비례)",
        "threshold": "주의 ≥ 20% · 위험 ≥ 40%",
    },
    {
        "key": "ted_proxy", "series": "90일 평균 SOFR − 3M T-Bill",
        "meaning": "초단기 달러 조달금리(SOFR 프리미엄)에서 무위험 3개월 국채금리(T-Bill)를 뺀 값. LIBOR 종료로 기존 TED 스프레드(3M LIBOR − T-Bill)를 SOFR 기반으로 대체한 프록시입니다.",
        "why": "은행 간 단기 자금시장의 스트레스 게이지입니다. 위기 국면(2008년 등)에는 급등하며, 넓어질수록 달러 펀딩 경색으로 해석합니다. 90일 평균을 써서 하루 노이즈는 완만합니다.",
        "score_range": "0.10%p → 0점, 1.00%p → 만점 30점 (선형 비례)",
        "threshold": "주의 ≥ 0.35%p · 위험 ≥ 0.75%p",
    },
    {
        "key": "sofr_iorb", "series": "SOFR − IORB",
        "meaning": "담보부 레포 사용금리(SOFR)에서 연준 지급준비금 이자율(IORB)을 뺀 값. SOFR가 정책 하한(IORB)을 웃돌기 시작하면 준비금·레포 시장이 빠듯하다는 뜻입니다.",
        "why": "2019년 9월 레포 위기와 2023년 은행 스트레스 때처럼, 준비금 희소나 딜러 대차대조표 압박이 나타나면 먼저 벌어지는 스프레드입니다. 단기 자금시장 경색의 실시간 신호입니다.",
        "score_range": "-0.05%p → 0점, +0.15%p → 만점 20점 (선형 비례)",
        "threshold": "주의 ≥ 0.00%p · 위험 ≥ +0.10%p",
    },
    {
        "key": "high_yield", "series": "BAMLH0A0HYM2 (ICE BofA HY OAS)",
        "meaning": "투기등급(HY) 회사채가 국채 위에 얹는 신용 스프레드(OAS). 기업 디폴트 위험에 대한 시장의 요구 보상이며, 리스크인verse 지표로 값이 커질수록 위험합니다.",
        "why": "신용사이클의 확인지표입니다. 자금시장 지표보다 늦게 움직이지만, 스프레드가 급확대되면 기업 차입비용 상승과 신규 발행 위축으로 실물 신용축소가 동반됩니다.",
        "score_range": "3.0%p → 0점, 8.0%p → 만점 30점 (선형 비례)",
        "threshold": "주의 ≥ 4.50%p · 위험 ≥ 6.00%p",
    },
]

DASHBOARD_PANELS: list[tuple[str, str, str]] = [
    ("지표1 · 연준 순유동성", "(연준 총자산 WALCL − 역레포 RRP − 재무부 TGA 잔액) ÷ 1e6 (조달러)", "상승 = 유동성 증가(위험자산 우호), 하락 = 긴축 환경. 연준 대차대조표가 민간에 실제로 공급되는 유동성 근사치입니다."),
    ("지표2 · SOFR-EFFR 스프레드", "(SOFR − EFFR) × 100 (bp)", "±5bp 정상, +5bp 경계, +10bp 초과는 레포 스트레스로 연준 개입 가능성을 경계합니다."),
    ("지표3 · 종합 유동성 지수 (Z-Score)", "원지표 = 은행 준비금 WTREGEN(조달러) − (SOFR−EFFR)(bp), 최근 252일 롤링 평균·표준편차로 정규화", "준비금이 많고 자금시장 스트레스가 낮을수록 원지표가 커집니다. Z > +1 유동성 과잉, Z < −1 유동성 부족으로 읽습니다."),
    ("지표4 · 준비금/GDP 비율", "은행 준비금(십억달러) ÷ 명목 GDP × 100 (%)", "10% 이상 충분, 8~10% 적정, 8% 미만은 준비금 희소·QT 종료 신호로 해석합니다."),
    ("지표5 · 신용 스프레드 (IG·HY OAS)", "IG: BAMLC0A0CM, HY: BAMLH0A0HYM2 (각 ×100, bp)", "확대 = 리스크 오프. HY 500bp 이상은 스트레스 구간입니다 (차트 점선은 IG 150bp·HY 400bp 참고선)."),
    ("지표6 · 금융상황지수 (NFCI·ANFCI)", "시카고 연준 NFCI (100여 개 금융지표 종합), ANFCI는 조정 버전", "양수 = 금융환경 긴축, 음수 = 완화, 0 = 역사적 평균. ±0.5 이상이면 완화/긴축이 뚜렷한 구간입니다."),
]

ADVANCED_PANELS: list[tuple[str, str]] = [
    ("상관 히트맵 · 60일 롤링 상관", "지표 간 Pearson 상관과 순유동성 기준 60일 롤링 상관. |r| > 0.7이면 강한 동조화, 음의 상관 구간은 분산·헷지 단서로 봅니다."),
    ("HMM 레짐 탐지 (3-State)", "은닉 마르코프 모델이 유동성 상태를 확장(Risk-On)·중립·수축(Risk-Off) 3개 레짐으로 분류한 확률입니다. 우세 확률이 바뀌면 국면 전환 신호로 봅니다."),
    ("유동성 레짐 지수 (LRI)", "유동성 지표 묶음을 RSI 스타일(0~100) 지수 하나로 압축한 값. 70 초과는 확장 국면, 30 미만은 수축 국면으로 해석합니다."),
    ("XGBoost LRI 예측 · 특성 중요도", "머신러닝이 LRI를 예측한 결과와 기여도가 큰 상위 15개 지표입니다. 예측 자체보다 어떤 지표가 레짐을 움직이는지 확인하는 보조 자료로 씁니다."),
    ("레짐별 시장 성과", "확장·중립·수축 레짐 구간별 주가(S&P 500 등)의 연평균 수익률·샤프·승률 통계입니다. 유동성과 주가의 관계 확인용으로, 과거 구간 통계이며 미래 수익을 보장하지 않습니다."),
]


def _ccri_guide_html(fred: dict) -> str:
    result = fred.get("result") or {}
    metrics = {m.get("key", ""): m for m in result.get("metrics", [])}
    rows = []
    for guide in CCRI_GUIDE:
        m = metrics.get(guide["key"], {})
        value = f"{m['value']:.2f}{m.get('unit', '')}" if isinstance(m.get("value"), (int, float)) else "-"
        score = f"{m['score']} / {m['max_score']}점" if "score" in m else "-"
        level = str(m.get("risk_level", "-"))
        badge_cls = {"정상": "pos", "주의": "warn", "위험": "neg"}.get(level, "")
        rows.append(
            f"<tr><td><strong>{_esc(m.get('name', guide['key']))}</strong><br>"
            f'<span class="muted small">{_esc(guide["series"])}</span></td>'
            f'<td>{_esc(guide["meaning"])}</td>'
            f'<td>{_esc(guide["why"])}</td>'
            f'<td class="small">{_esc(guide["score_range"])}<br>{_esc(guide["threshold"])}</td>'
            f"<td>{_esc(value)}</td><td>{_esc(score)}</td>"
            f'<td><span class="badge {badge_cls}">{_esc(level)}</span></td></tr>'
        )
    ccri = result.get("ccri_score", "-")
    level_now = result.get("ccri_level", "")
    rows.append(
        f'<tr><td><strong>CCRI 종합지수</strong><br><span class="muted small">4개 지표 점수 합산 (0~100)</span></td>'
        f"<td>아래 4개 지표 점수의 합. 각 지표는 구간 안에서 선형 비례로 배점화됩니다 (예: TED 0.10%p=0점 ~ 1.00%p=30점).</td>"
        f"<td>어느 한 지표만 급등해도 종합이 오르지만, 자금시장·신용·은행대출을 함께 보므로 단일 지표 노이즈에 덜 취약합니다.</td>"
        f'<td class="small">정상 0~34 · 주의 35~64 · 위험 65~100</td>'
        f"<td>-</td><td><strong>{_esc(ccri)} / 100점</strong></td>"
        f'<td><span class="badge {"pos" if level_now == "정상" else "warn" if level_now == "주의" else "neg"}">{_esc(level_now or "-")}</span></td></tr>'
    )
    return f"""<section class="card" id="ccri-guide">
  <div class="card-head"><h2>CCRI 종합지수 구성과 지표별 해설</h2><span class="muted small">산출 로직: fred/credit_crunch_risk_report.py</span></div>
  <p><strong>종합지수 산식:</strong> CCRI = SLOOS 점수(0~20) + TED proxy 점수(0~30) + SOFR-IORB 점수(0~20) + HY 스프레드 점수(0~30). 등급은 0~34 정상, 35~64 주의, 65~100 위험입니다.</p>
  <div style="overflow-x:auto"><table class="data">
    <thead><tr><th>지표</th><th>무엇을 측정하나</th><th>왜 신용경색 신호인가</th><th>점수화 구간 · 주의/위험 기준</th><th>현재값</th><th>현재 점수</th><th>판정</th></tr></thead>
    <tbody>
{chr(10).join(rows)}
    </tbody>
  </table></div>
  <p class="muted small">주의: 이 점수는 보고서 자체의 규칙 기반 스코어이며 투자 권유가 아닙니다. SLOOS는 분기 지표라 일별 지표와 시차가 있습니다.</p>
</section>"""


def _dashboard_guide_html() -> str:
    core_rows = "\n".join(
        f"<tr><td><strong>{_esc(name)}</strong></td><td>{_esc(formula)}</td><td>{_esc(reading)}</td></tr>"
        for name, formula, reading in DASHBOARD_PANELS
    )
    adv_rows = "\n".join(
        f"<tr><td><strong>{_esc(name)}</strong></td><td>{_esc(desc)}</td></tr>"
        for name, desc in ADVANCED_PANELS
    )
    return f"""<section class="card" id="dashboard-guide">
  <div class="card-head"><h2>유동성 대시보드 패널별 해설</h2><span class="muted small">산출 로직: fred/liquidity_dashboard.py</span></div>
  <p><strong>종합 유동성 지수(Z-Score)의 구성항목:</strong> ① 은행 준비금(WTREGEN, 조달러) ② 종단금리 스트레스(SOFR−EFFR, bp)를 뺀 값입니다. 즉 원지표 = 준비금 − 스프레드(bp)로 정의하고, 최근 252일 롤링 평균·표준편차로 표준화해 Z-Score를 만듭니다. 준비금이 늘고 자금시장 스트레스가 낮을수록 Z가 높아집니다.</p>
  <h3>핵심 지표 1~6</h3>
  <div style="overflow-x:auto"><table class="data">
    <thead><tr><th>패널</th><th>구성 · 산식</th><th>해석 기준</th></tr></thead>
    <tbody>
{core_rows}
    </tbody>
  </table></div>
  <h3>고급 분석 패널</h3>
  <div style="overflow-x:auto"><table class="data">
    <thead><tr><th>패널</th><th>설명</th></tr></thead>
    <tbody>
{adv_rows}
    </tbody>
  </table></div>
</section>"""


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
    <div class="nav-group">지정학</div>
    <a href="iran.html">이란 공습 수혜 10선</a>
    <div class="nav-group">FRED</div>
    <a class="sub" href="fred.html#credit-crunch">신용경색 리포트</a>
    <a class="sub" href="fred.html#ccri-guide">CCRI 구성·해설</a>
    <a class="sub" href="fred.html#liquidity">유동성 대시보드</a>
    <a class="sub" href="fred.html#dashboard-guide">패널별 해설</a>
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
            companies = us_theme.get("companies", {})
            cat_tickers = us_theme.get("catalog_tickers", {}).get(key, meta.get("tickers_present", []))
            rets = meta.get("per_ticker_return_pct", {})
            ordered = sorted(cat_tickers, key=lambda t: (t not in rets, -rets.get(t, 0.0)))
            const_rows = "\n".join(
                f"<tr><td><strong>{_esc(t)}</strong></td>"
                f"<td>{_esc(companies.get(t, {}).get('ko', t))}</td>"
                f"<td class=\"muted\">{_esc(companies.get(t, {}).get('en', ''))}</td>"
                f"<td>{_esc(companies.get(t, {}).get('desc', ''))}</td>"
                f"<td>{_badge(rets.get(t)) if t in rets else '-'}</td></tr>"
                for t in ordered
            )
            const_table = (
                f'<h3>구성종목 ({len(ordered)}종목)</h3>'
                f'<div style="overflow-x:auto"><table class="data"><thead><tr><th>티커</th><th>기업 (한글)</th><th>영문명</th><th>설명</th><th>50거래일 수익률</th></tr></thead>'
                f"<tbody>{const_rows}</tbody></table></div>"
                if ordered else ""
            )
            sections.append(
                f'<section class="card" id="{key}"><div class="card-head"><h2>{_esc(title)} 지수</h2>{_badge(meta.get("total_return_pct"))}</div>'
                f'<p class="muted small">최근 50거래일 · { _esc(period) } · 동일가중 지수(시작=100)</p>'
                f'<img class="chart-img" src="content/us-theme/{run}/{name}" alt="{_esc(title)} 50거래일 지수">'
                f"{const_table}</section>"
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
    iran_data: dict | None = None
    iran_path = ROOT / "publisher" / "iran_strike_picks.json"
    if iran_path.exists():
        try:
            iran_data = json.loads(iran_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log(f"iran picks load failed: {exc}")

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
    if iran_data:
        top3 = " · ".join(f"{p['name']}({p['code']})" for p in iran_data.get("picks", [])[:3])
        overview_cards.append(f"""<section class="card">
  <div class="card-head"><h3>이란 공습 수혜 중소형주 10선</h3><a class="btn ghost" href="iran.html">상세 보기</a></div>
  <p class="small muted">{_esc(iran_data.get("generated", ""))} 기준 · 지난 개전 구간(Merge 파르켓 이벤트 분석) + 이번 재개 공습 성격 반영</p>
  <p><strong>상위 후보:</strong> {_esc(top3)}</p>
</section>""")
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
{_ccri_guide_html(fred)}
<section class="card" id="liquidity">
  <div class="card-head"><h2>유동성 대시보드</h2><span class="muted small">파일 기준 {_esc(fred.get("liquidity_dashboard", "-"))}{liq_note}</span></div>
  <img class="chart-img" src="content/fred/liquidity_dashboard.png" alt="FRED 유동성 대시보드">
</section>
{_dashboard_guide_html()}"""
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

    # ---- Iran strike picks --------------------------------------------------
    if iran_data:
        logic_rows = "\n".join(
            f"<tr><td>{_esc(c.get('from', ''))}</td><td>{_esc(c.get('to', ''))}</td><td>{_esc(c.get('implication', ''))}</td></tr>"
            for c in iran_data.get("logic_changes", [])
        )
        pick_rows = "\n".join(
            f"<tr><td><strong>{_esc(p['name'])} ({_esc(p['code'])})</strong></td>"
            f"<td>{_esc(p.get('sector', ''))}</td><td>{_esc(p.get('logic', ''))}</td>"
            f"<td>{_badge(p.get('prev_mar03'))}</td><td>{_badge(p.get('prev_mar05'))}</td><td>{_badge(p.get('prev_mar10'))}</td>"
            f"<td class=\"small\">{_esc(p.get('mktcap', ''))}</td></tr>"
            for p in iran_data.get("picks", [])
        )
        leader_rows = "\n".join(
            f"<tr><td><strong>{_esc(p['name'])} ({_esc(p['code'])})</strong></td><td>{_esc(p.get('note', ''))}</td></tr>"
            for p in iran_data.get("previous_leaders", [])
        )
        iran_body = f"""<section class="card">
  <div class="card-head"><h2>{_esc(iran_data.get("title", "이란 공습 수혜주"))}</h2><span class="muted small">작성 {_esc(iran_data.get("generated", ""))} · Merge 파르켓 이벤트 분석</span></div>
  <p><strong>지난번 공습:</strong> {_esc(iran_data.get("prev_event", ""))}</p>
  <p><strong>이번 재개:</strong> {_esc(iran_data.get("current_event", ""))}</p>
</section>
<section class="card">
  <h2>논리가 바뀐 점</h2>
  <div style="overflow-x:auto"><table class="data"><thead><tr><th>지난번(2026년 2~3월)</th><th>이번(2027년 1월 재개)</th><th>수혜 논리에 미치는 영향</th></tr></thead><tbody>
{logic_rows}
  </tbody></table></div>
</section>
<section class="card">
  <h2>중소형주 수혜주 10선</h2>
  <p class="muted small">지난번 컬럼은 개전 첫 거래일 2026-03-03부터의 누적 등락률(%)입니다. 선정 기준은 이벤트 구간 수익률·지속성과 이번 공습 성격의 정합성을 함께 본 것입니다.</p>
  <div style="overflow-x:auto"><table class="data"><thead><tr><th>종목</th><th>섹터</th><th>선정 논리</th><th>지난번 개전일</th><th>3거래일 누적</th><th>10거래일 누적</th><th>시총 규모</th></tr></thead><tbody>
{pick_rows}
  </tbody></table></div>
</section>
<section class="card">
  <h2>지난번 대장주 중 10선에서 제외한 종목</h2>
  <div style="overflow-x:auto"><table class="data"><thead><tr><th>종목</th><th>제외 사유</th></tr></thead><tbody>
{leader_rows}
  </tbody></table></div>
  <p class="muted small">{_esc(iran_data.get("notes", ""))}</p>
</section>"""
        write_page("iran.html", "이란 공습 수혜", "지난 공습 이벤트 분석과 중소형주 10선", iran_body)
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
