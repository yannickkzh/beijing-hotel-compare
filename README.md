---
title: Beijing Hotel Rate Parity Dashboard
emoji: 🏨
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 8000
---

# Beijing Hotel Distribution & Rate Parity Intelligence Dashboard
**北京酒店多渠道定价与收益分析平台（独立作品集项目 / Independent Academic Portfolio Project）**

> **Live Interactive Observatory (GitHub Pages)**: https://yannickkzh.github.io/beijing-hotel-compare/  
> **Author**: Yukun Zhang (Yannick) · BSc in Hospitality Management, **Beijing Hospitality Institute**  
> **Domain Focus**: Revenue Management · Rate Parity · Wholesaler Leakage · Serverless Longitudinal Panel Data

---

## 1. Executive Summary / 项目背景与商业问题

In modern hospitality revenue management, **rate parity** (keeping consistent pricing across direct and third-party OTA channels) directly affects brand integrity, customer trust, and net RevPAR (due to varying OTA commission structures).

This independent project builds a live **multi-channel hotel distribution & rate parity dashboard** focused on the **Beijing market**, integrating **7,531 baseline properties** and **2,784 live-rate-enabled hotels** across major international channels (**Booking.com**, **Trip.com**, **Agoda**, and **TripAdvisor multi-OTA aggregation**).

在现代酒店收益管理中，**价格一致性（Rate Parity）**直接关系到品牌定价权、顾客信任度与净每间可售房收入（RevPAR）。本项目围绕北京酒店市场，独立构建了一套多渠道实时比价与价格一致性诊断平台，覆盖 **7,531 家全城基准酒店**与 **2,784 家可实时比价门店**，直连 **Booking.com / Trip.com / Agoda / TripAdvisor 聚合渠道**。

---

## 2. Core Features / 核心功能亮点

1. **Analytics & KPI Dashboard（行业数据洞察看板）**
   - Real-time KPIs: total baseline inventory, live-rate coverage, 16 Beijing districts, 12 major hotel groups (Marriott, Hilton, IHG, Hyatt, Shangri-La, Accor, H World, Atour, Jin Jiang, BTG Homeinns, etc.).
   - Interactive Chart.js visualizations: **Supply Distribution by District (Top 10)** & **Property Tier Segmentation**.
2. **Automated Rate Parity & Cross-Border Tax Calibration（价格一致性诊断与含税口径校准）**
   - Tracks **Median / Mean / IQR / Max Undercut** against the Major OTA median benchmark (`< 2%` In Parity, `2% – 5%` Minor Variance, `> 5%` Severe Leakage) alongside **High–Low Spread** across channels.
   - Supplements raw pre-tax Xotelo feeds with an **`n=6` paired 3-platform tax-inclusive rate fence audit** (`Ctrip CN` vs. `Trip.com` vs. `Booking.com`), confirming that China's `16.6%` compounded service charge + VAT explains apparent pre-tax disparities (3 flagship hotels verified at `0.0%` true tax-inclusive gap).
3. **Strict Cross-Platform Entity Resolution（跨平台实体对齐算法）**
   - Combines **Haversine geospatial distance (`< 150m`)** with **strict bilingual brand-token matching** (e.g., `Home Inn ↔ 如家`, `Ji Hotel ↔ 全季`, `Marriott ↔ 万豪`) to prevent false-positive merges in dense urban blocks.
   - Applies a *precision-over-recall* policy: unmatched properties retain their verified original English names rather than attaching erroneous nearby Chinese names.
4. **LBS Spatial & Granular Filtering（携程/美团级位置与条件筛选）**
   - Two-level **Beijing Subway Line → Exact Station** selector (15 lines) with dynamic Haversine distance filtering (`0.5km – 10km`).
   - ¥50-step price ceiling filter, star-tier segmentation, guest rating filter, and `中文 / EN` bilingual UI toggle.
5. **Performance & Caching Architecture（缓存与数据一致性保障）**
   - Date-isolated SQLite snapshots (`price_snapshots_v2` keyed by `(hotel_id, checkin, checkout)`) prevent cross-date price contamination.
   - Bounded LRU in-memory cache (15-min TTL) + non-blocking concurrent live-rate queue.

---

## 3. System Architecture / 系统架构

```mermaid
flowchart LR
    CRON["GitHub Actions (Daily 10:00 CST)"] --> SAMPLE["scripts/sample_rate_parity.py (Top 50 Dual-Ranking Cohort, T+1/T+7)"]
    SAMPLE --> CSV["data/beijing_rate_parity_samples.csv"]
    AUDIT["data/domestic_vs_inbound_audit.csv (n=6 Tax-Incl. Audit)"] --> AGG["scripts/build_panel_summary.py"]
    CSV --> AGG
    AGG --> JSON["docs/panel_summary.json"]
    JSON --> PAGES["GitHub Pages: 3-Tab Observatory + A4 PDF Brief"]
    DB["SQLite Baseline (7,531 Properties)"] --> EXPLORER["docs/data.json (2,784 Live-Linked)"]
    EXPLORER --> PAGES
```

---

## 4. Known Limitations & Future Roadmap / 实证局限与展望

1. **Tax & Room-Type Granularity（税费与房型口径）**: Public aggregator rates may exclude local taxes or package attributes (breakfast, cancellation flexibility). Rates without explicit `tax` payloads are transparently labeled `基准价(税费另计)`.
2. **Direct Domestic OTA Anti-Bot Constraints**: Domestic platforms (Ctrip CN, Meituan, Fliggy) enforce strict login walls and bot protection for anonymous requests; the project intentionally focuses on international OTA channels with verifiable live quotes for academic integrity and reproducibility.
3. **Future Enhancements**:
   - Historical price-series tracking (ADR trend curves over booking lead time).
   - Direct official affiliate API integration (Trip.com / Booking.com Affiliate).
   - Cloud deployment with PostgreSQL (Supabase) and automated CI/CD via GitHub + Render.

---

## 5. Quick Start / 本地运行

### 60s Local FastAPI Live Demo / 60 秒本地实时引擎演示
> Static GitHub Pages hosts the automated daily panel; run FastAPI locally for on-demand multi-OTA live refreshes. *(Demo GIF/video placeholder reserved for portfolio submission.)*

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Open `http://127.0.0.1:8000` in your browser. Click **EN / 中文** on the top-right to switch between English and Chinese views.

### Dynamic Date Deep Links / 动态日期深链接 (`data/sample_deep_links.json`)
Store **clean base hotel URLs** (without hardcoded dates) under `booking`, `trip_com`, and `agoda`. `scripts/build_panel_summary.py` automatically appends platform-specific check-in/check-out parameters (`Booking`: `checkin/checkout`, `Trip.com`: `checkIn/checkOut`, `Agoda`: `checkIn` + `los`).

### Run Automated Tests / 运行自动化测试

```bash
python -m pytest tests/test_international_platforms.py -v
```
