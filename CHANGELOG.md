# Changelog & Methodology Evolution · 版本与方法论迭代日志

> Every major iteration of **Beijing Hotel Distribution & Rate Parity Observatory** reflects a concrete data-quality, methodology, or engineering issue identified and resolved during independent research at **Beijing Hospitality Institute**.

---

## [v0.7] — 2026-12-28 · Exact Channel Allowlist & Editorial Warm Luxury Redesign (奢华暖金视觉重构 + 暗黑模式)
- **Issue Identified (发现问题)**:
  1. Substring channel matching (`"hotels.com" in s`) misclassified `ZenHotels.com` (169 rows) and `Radissonhotels.com` (4 rows) as `Major OTA`, and `Sofitel` (`Accor`, 4 rows) as `Wholesaler / Meta`.
  2. Default blue-white admin aesthetic lacked luxury hospitality identity, brand anchors, tabular numeric alignment, and dark-mode ergonomics.
- **Resolution (迭代方案)**:
  - Replaced loose substring matching with strict exact allowlist sets in both `scripts/build_panel_summary.py` and `scripts/sample_rate_parity.py`, backfilled 177 historical CSV rows (`Wholesaler Win Share` corrected to `46.7%`, `Median Undercut` to `9.7%`).
  - Redesigned `docs/index.html` into **Editorial Warm Gold Luxury** (`#FAF8F5` warm ivory + `#B68D4C` champagne gold + Cormorant Garamond serif + JetBrains Mono `tabular-nums`) with one-click **Dark Obsidian Mode** (`#090D16`), a **10-group clickable hotel brand logo wall**, inline vector **OTA brand icons** (`Booking.com`, `Trip.com`, `Agoda`, `Expedia`, `Hotels.com`, `TripAdvisor`, Official Direct, Wholesaler), and white-background print PDF enforcement.

---

## [v0.6] — 2026-12-28 · Stage B+C Analytics, n=6 Tax Calibration & Full-Site Pure-EN / Bilingual-ZH UX
- **Issue Identified (发现问题)**:
  1. Raw pre-tax Xotelo spreads required paired tax-inclusive verification against domestic Ctrip CN checkout totals.
  2. Dense Tab 1 analytics overwhelmed 30-second portfolio reviewers; hardcoded summary numbers risked going stale; Chinese strings leaked into EN mode across expanded charts, Tab 2, Tab 3 PDF brief, and modals; missing tier days plotted fake zeros on the daily trend line.
- **Resolution (迭代方案)**:
  - Completed **n=6 paired 3-platform tax-inclusive rate fence audit** (`data/domestic_vs_inbound_audit.csv`), empirically proving `0.0%` true tax-inclusive parity at 3 flagship Beijing hotels (Mandarin Oriental Qianmen, JEN Beijing, Grand Hyatt) and validating China's `16.6%` compounded service + VAT basis.
  - Added **Median / IQR / Max Undercut** distribution metrics, **Top 15 Undercut**, **Ranking Source** & **Brand Governance** group comparisons, and dynamic per-platform date deep-link builder (`34/36` verified exact base URLs in `data/sample_deep_links.json`).
  - Redesigned Tab 1 with an **auto-synced 30-Second Executive Takeaways** header and collapsible detailed analytics (`<details>` with Chart.js `resize()` guard), fixed `null` gap handling on `daily_trend`, added `cache: "no-store"`, and enforced **100% pure English in EN mode / bilingual Chinese+English in ZH mode** across all 3 Tabs and A4 PDF export.

---

## [v0.5] — 2026-12-28 · Top 50 Dual-Ranking Golden Cohort (北京双榜 Top 50 黄金队列)
- **Issue Identified (发现问题)**: Automated candidate ranking prioritized properties with existing Chinese names, inadvertently pulling suburban/airport/duplicate listings into the top 50 while burying flagship Beijing icons stored under English-only names.
- **Resolution (迭代方案)**:
  - Re-queried all 2,784 Xotelo-linked properties ignoring `name_zh` presence.
  - Curated a 100% manually verified **`data/top50_cohort.csv`** (`50 unique keys`, 0 duplicates; Pan Pacific locked to verified primary key `g294212-d12730758`; 4 unmatched luxury properties documented as inbound distribution blind spots: Fairmont Beijing, China World Hotel, Legendale, VUE Houhai).
  - Upgraded `scripts/sample_rate_parity.py` to CSV-driven architecture with **2.2–3.8s random polite jitter**, **exponential backoff (max 2 retries)**, and **HTTP 429 auto-throttle**.
- **Cohort Composition (队列结构)**: `Dual_Top` **34** ｜ `TripAdvisor_Top` **8** ｜ `Ctrip_Top` **8** (`International_Chain` **36** / `Domestic_Chain` **8** / `Independent` **6**).

---

## [v0.4] — 2026-12-28 · 3-Tab Empirical Parity Observatory (实证监测看板上线)
- **Issue Identified (发现问题)**: Static catalog view hid the highest-value asset—the daily longitudinal CSV accumulated by GitHub Actions—and used single-language jargon that reduced accessibility.
- **Resolution (迭代方案)**:
  - Added `scripts/build_panel_summary.py` generating `docs/panel_summary.json` automatically inside GitHub Actions.
  - Rebuilt `docs/index.html` into a **3-Tab Observatory**: Empirical Dashboard (4 KPIs, Win Rate, Daily Trend, T+1 vs. T+7, Latest Rate Matrix), 7,531 Market Explorer (¥50 price slider, rating filter, confidence badges), and printable English Research Brief.
  - Implemented **accurate bilingual terminology** (`中文 · English`) across all RAG alert badges (`<2% In Parity` / `2–5% Minor Variance` / `>5% Severe Leakage`), KPIs, table headers, and a 10-term RM Glossary.
  - Added `+16.6%` estimated tax-inclusive reference toggle (`10% Service Charge + 6% VAT compounded`) and early-stage `Day N` status banner.
- **Data Milestone**: Merged 4 consecutive days (**460 real observations**) from GitHub Actions with zero data loss (`73b97a6`, `21b2457`).

---

## [v0.3] — 2026-12-24 · Serverless Longitudinal Pipeline (无服务器纵向数据管道)
- **Issue Identified (发现问题)**: Free cloud PaaS hosts introduced card verification (Render), paid Docker requirements (HF Spaces), or SMS blocks (Vercel).
- **Resolution (迭代方案)**:
  - Pivoted to **GitHub Pages** (`docs/index.html` + `docs/data.json`, zero cold-start, permanent HTTP 200) paired with **GitHub Actions** daily cron (`02:00 UTC` / `10:00 CST`) appending real quotes to `data/beijing_rate_parity_samples.csv`.
- **Commits**: `c257678`, `b6accd9`, `2b47b82` → `225782c`.

---

## [v0.2] — 2026-12-24 · International OTA Matrix & Strict Entity Resolution (国际渠道与严格实体对齐)
- **Issue Identified (发现问题)**:
  1. Pure geospatial matching (`<250m`) caused cross-brand mismatches in dense urban blocks (e.g., matching a nearby Home Inn to a Ji Hotel).
  2. Domestic OTAs (Ctrip CN / Meituan / Fliggy) enforced strict login walls/anti-bot gates for anonymous requests.
- **Resolution (迭代方案)**:
  - Re-architected entity resolution to **Haversine `<150m` + strict bilingual brand-token matching** (*precision over recall*), retaining original English names for unmatched properties (`2,583` reverted safely; `201` strictly verified).
  - Switched live quoting to **Xotelo/TripAdvisor free public API** covering **2,784 live-linked Beijing hotels** across `Booking.com`, `Trip.com`, `Agoda`, and secondary wholesalers, with date-isolated SQLite snapshots (`price_snapshots_v2`).
  - Added portfolio analytics API (`/api/analytics`), Chart.js visualizations, Rate Parity diagnostic banner, and bilingual `README.md`.
- **Commit**: `1196eab`.

---

## [v0.1] — 2026-12-24 · Initial MVP Prototype (初始原型)
- Built initial FastAPI + SQLite Beijing hotel comparison MVP, synced baseline AMap hotel inventory (4,700+ properties), room-type normalization engine, and automated tests.
- **Commit**: `c6f6d15`.
