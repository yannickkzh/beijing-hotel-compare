"""
生成 GitHub Pages 静态作品集版本（docs/data.json + docs/index.html）。
零后端、零绑卡、永久免费、全球秒开：
https://yannickkzh.github.io/beijing-hotel-compare/
"""
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from app.database import get_analytics_summary, get_connection, _classify_hotel
from app.geo_data import (
    BEIJING_ADMIN_DISTRICTS,
    LANDMARK_ANCHORS,
    SUBWAY_LINES,
    find_nearest_subway,
    get_subway_lines_with_stations,
    normalize_district,
)

DOCS_DIR = ROOT_DIR / "docs"
DOCS_DIR.mkdir(parents=True, exist_ok=True)


def export_data() -> None:
    analytics = get_analytics_summary()
    conn = get_connection()
    cur = conn.cursor()

    # 读取最新快照（若有）
    snaps = {}
    try:
        for hid, lp, src, ci, co in cur.execute(
            "SELECT hotel_id, lowest_price, source, checkin, checkout FROM price_snapshots_v2"
        ).fetchall():
            snaps[int(hid)] = {"p": float(lp), "s": str(src), "ci": str(ci), "co": str(co)}
    except Exception:
        pass

    # 导出全部 2,784 家绑定国际实时源的北京酒店（体积紧凑、前端秒加载）
    cur.execute(
        """
        SELECT id, name, COALESCE(name_en, ''), district, address, star_rating, latitude, longitude, ctrip_id
        FROM hotels
        WHERE ctrip_id LIKE 'g%'
        ORDER BY star_rating DESC, id ASC
        """
    )
    rows = cur.fetchall()
    conn.close()

    hotels_out = []
    for hid, name, name_en, district, address, star_rating, lat, lon, ctrip_id in rows:
        brand, star_tier, price_tier, est_price = _classify_hotel(name, float(star_rating))
        nearest_sub, sub_lines, _ = find_nearest_subway(float(lat), float(lon))
        item = {
            "id": int(hid),
            "n": name,
            "e": name_en or name,
            "d": normalize_district(district),
            "r": round(float(star_rating), 1),
            "la": round(float(lat), 4),
            "lo": round(float(lon), 4),
            "b": brand.split("(")[0],
            "t": star_tier,
            "ep": est_price,
            "k": ctrip_id,
            "ns": nearest_sub or "",
            "sl": sub_lines,
        }
        if int(hid) in snaps:
            item["sp"] = snaps[int(hid)]
        hotels_out.append(item)

    payload = {
        "analytics": analytics,
        "districts": BEIJING_ADMIN_DISTRICTS,
        "subway_lines": list(SUBWAY_LINES.keys()),
        "subway_map": get_subway_lines_with_stations(),
        "anchors": LANDMARK_ANCHORS,
        "hotels": hotels_out,
    }
    out_path = DOCS_DIR / "data.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"已导出 docs/data.json：{len(hotels_out)} 家酒店，大小 {out_path.stat().st_size / 1024:.1f} KB")


def write_static_html() -> None:
    html = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Beijing Hotel Distribution & Rate Parity Dashboard</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
  <style>
    :root {
      --bg:#f3f6fb; --card:#fff; --navy:#0b1b3a; --primary:#0066ff; --accent:#ff385c;
      --accent-soft:#fff1f3; --text:#0f172a; --sub:#475569; --muted:#64748b; --border:#e2e8f0;
      --green:#059669; --green-soft:#ecfdf5; --amber:#b45309; --amber-soft:#fffbeb;
      --radius:12px; --shadow:0 1px 3px rgba(15,23,42,.06);
    }
    *{box-sizing:border-box;margin:0;padding:0;}
    body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--text);line-height:1.5;}
    header{background:linear-gradient(135deg,#0b1b3a,#102a5c);color:#fff;padding:16px 20px;position:sticky;top:0;z-index:40;box-shadow:0 2px 12px rgba(11,27,58,.18);}
    .header-inner{max-width:1280px;margin:0 auto;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;}
    .logo{font-size:19px;font-weight:800;display:flex;align-items:center;gap:10px;}
    .logo-badge{background:var(--accent);padding:2px 8px;border-radius:6px;font-size:11px;font-weight:700;}
    .header-right{display:flex;align-items:center;gap:10px;font-size:12px;color:#cbd5e1;flex-wrap:wrap;}
    .lang-btn{background:rgba(255,255,255,.15);color:#fff;border:1px solid rgba(255,255,255,.3);border-radius:16px;padding:4px 12px;font-size:12px;font-weight:700;cursor:pointer;}
    .wrap{max-width:1280px;margin:16px auto;padding:0 16px;}
    .kpi-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:12px;}
    .kpi-card{background:#fff;border:1px solid var(--border);border-radius:var(--radius);padding:14px 16px;box-shadow:var(--shadow);}
    .kpi-label{font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.03em;}
    .kpi-val{font-size:24px;font-weight:800;color:var(--navy);margin-top:2px;}
    .kpi-sub{font-size:11px;color:var(--green);font-weight:600;margin-top:2px;}
    .charts-grid{display:grid;grid-template-columns:1.5fr 1fr;gap:12px;margin-bottom:14px;}
    .chart-card{background:#fff;border:1px solid var(--border);border-radius:var(--radius);padding:14px 16px;box-shadow:var(--shadow);height:230px;display:flex;flex-direction:column;}
    .chart-title{font-size:13px;font-weight:700;margin-bottom:8px;}
    .chart-box{position:relative;flex:1;min-height:0;}
    .filter-card{background:#fff;border:1px solid var(--border);border-radius:var(--radius);padding:14px;box-shadow:var(--shadow);margin-bottom:14px;}
    .search-row{display:grid;grid-template-columns:minmax(220px,2fr) 150px 150px 180px;gap:8px;margin-bottom:10px;}
    .filter-row{display:grid;grid-template-columns:repeat(5,minmax(0,1fr)) auto;gap:8px;align-items:end;}
    .search-wrap{position:relative;display:flex;align-items:center;}
    .search-icon{position:absolute;left:11px;width:15px;height:15px;color:var(--muted);pointer-events:none;}
    input,select{width:100%;padding:8px 10px;border:1.5px solid #cbd5e1;border-radius:8px;font-size:13px;background:#fff;outline:none;}
    #qInput{padding-left:34px;}
    label{display:block;font-size:11px;font-weight:700;color:var(--muted);margin-bottom:3px;}
    .btn{padding:8px 12px;border-radius:8px;border:1px solid var(--border);background:#f1f5f9;font-size:12px;font-weight:600;cursor:pointer;white-space:nowrap;}
    .btn-primary{background:var(--primary);border-color:var(--primary);color:#fff;}
    .main-grid{display:grid;grid-template-columns:minmax(320px,460px) minmax(0,1fr);gap:14px;align-items:start;}
    .list-col{display:flex;flex-direction:column;gap:9px;max-height:680px;overflow-y:auto;}
    .card{background:#fff;border:1.5px solid var(--border);border-radius:var(--radius);padding:12px;cursor:pointer;display:flex;justify-content:space-between;gap:10px;box-shadow:var(--shadow);}
    .card:hover{border-color:var(--primary);}
    .card.active{border-color:var(--accent);background:var(--accent-soft);}
    .h-name{font-size:14px;font-weight:700;word-break:break-word;}
    .h-en{font-size:11px;color:var(--muted);margin:2px 0;}
    .h-geo{font-size:11px;color:#0369a1;margin:4px 0;}
    .tags{display:flex;flex-wrap:wrap;gap:4px;margin-top:4px;}
    .tag{font-size:11px;font-weight:600;padding:1px 6px;border-radius:4px;}
    .tag-d{background:#e0f2fe;color:#0369a1;}
    .tag-b{background:#f1f5f9;color:#334155;}
    .tag-t{background:var(--amber-soft);color:var(--amber);}
    .tag-r{background:#dbeafe;color:#1d4ed8;}
    .price-col{text-align:right;min-width:78px;flex-shrink:0;}
    .price-num{font-size:18px;font-weight:800;color:var(--accent);}
    .detail{background:#fff;border:1px solid var(--border);border-radius:var(--radius);padding:18px;box-shadow:var(--shadow);position:sticky;top:76px;}
    .ota-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:14px 0;}
    .ota-card{border:1px solid var(--border);border-radius:10px;padding:12px;background:#f8fafc;display:flex;flex-direction:column;gap:8px;}
    .ota-btn{display:block;text-align:center;text-decoration:none;background:var(--navy);color:#fff;padding:7px 10px;border-radius:6px;font-size:12px;font-weight:700;}
    .ota-btn:hover{opacity:.9;}
    .parity-box{padding:10px 14px;border-radius:10px;background:#eff6ff;border:1px solid #bfdbfe;color:#1e40af;font-size:13px;margin:10px 0;}
    footer{text-align:center;font-size:12px;color:var(--muted);padding:24px 16px;}
    @media(max-width:960px){
      .kpi-grid{grid-template-columns:repeat(2,1fr);}
      .charts-grid,.main-grid,.search-row{grid-template-columns:1fr;}
      .filter-row{grid-template-columns:repeat(2,1fr);}
      .detail{position:static;}
    }
  </style>
</head>
<body>
  <header>
    <div class="header-inner">
      <div class="logo">京住比价 <span class="logo-badge">Rate Parity Portfolio</span></div>
      <div class="header-right">
        <span id="hSub">Beijing Hotel Multi-Channel Distribution Dashboard · Beijing Hospitality Institute</span>
        <button id="langBtn" class="lang-btn" type="button">EN / 中文</button>
      </div>
    </div>
  </header>

  <div class="wrap">
    <div class="kpi-grid">
      <div class="kpi-card"><div class="kpi-label" id="k1l">全城基准库酒店</div><div class="kpi-val" id="kTotal">—</div><div class="kpi-sub">AMap + TripAdvisor/Xotelo</div></div>
      <div class="kpi-card"><div class="kpi-label" id="k2l">国际渠道可直达门店</div><div class="kpi-val" id="kLive">—</div><div class="kpi-sub">Booking / Trip.com / Agoda</div></div>
      <div class="kpi-card"><div class="kpi-label" id="k3l">覆盖北京行政区</div><div class="kpi-val">16</div><div class="kpi-sub">15 Subway Lines Linked</div></div>
      <div class="kpi-card"><div class="kpi-label" id="k4l">主流酒店集团</div><div class="kpi-val">12</div><div class="kpi-sub" id="kSnap">Static Cloud Portfolio Build</div></div>
    </div>

    <div class="charts-grid">
      <div class="chart-card"><div class="chart-title" id="c1t">北京 Top 10 行政区酒店供给分布 (Supply by District)</div><div class="chart-box"><canvas id="distChart"></canvas></div></div>
      <div class="chart-card"><div class="chart-title" id="c2t">酒店星级/档次结构 (Tier Segmentation)</div><div class="chart-box"><canvas id="tierChart"></canvas></div></div>
    </div>

    <div class="filter-card">
      <div class="search-row">
        <div class="search-wrap">
          <svg class="search-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
          <input id="qInput" type="text" placeholder="Search Chinese/English name (e.g. Mandarin, 全季, Marriott)" />
        </div>
        <input id="ciInput" type="date" />
        <input id="coInput" type="date" />
        <select id="anchorSel"></select>
      </div>
      <div class="filter-row">
        <div><label id="lDist">行政区</label><select id="distSel"><option value="">全部区域 / All</option></select></div>
        <div><label id="lSubway">地铁线</label><select id="subSel"><option value="">全部地铁线 / All</option></select></div>
        <div><label id="lStation">具体站点</label><select id="staSel" disabled><option value="">先选地铁线</option></select></div>
        <div><label id="lTier">星级档次</label><select id="tierSel"><option value="">全部星级 / All</option><option value="奢华五星">奢华五星 Luxury</option><option value="高端四星/五星">高端四星/五星 Upscale</option><option value="舒适中端">舒适中端 Midscale</option><option value="经济连锁">经济连锁 Economy</option></select></div>
        <div><label id="lSort">排序</label><select id="sortSel"><option value="dist">距离最近 Distance ↑</option><option value="rating">评分最高 Rating ↓</option><option value="price">参考档位 Price ↑</option></select></div>
        <button id="resetBtn" class="btn" type="button">重置 / Reset</button>
      </div>
      <div id="metaInfo" style="font-size:12px;color:var(--muted);margin-top:8px;">Loading dataset...</div>
    </div>

    <div class="main-grid">
      <div id="listCol" class="list-col"></div>
      <aside id="detailPanel" class="detail"><div style="color:var(--muted);font-size:13px;">Select a property on the left to inspect multi-channel booking links & live rate parity details.</div></aside>
    </div>
  </div>

  <footer>
    Independent Academic Portfolio Project · Author: Yukun Zhang (Yannick), <strong>Beijing Hospitality Institute</strong><br/>
    <a href="https://github.com/yannickkzh/beijing-hotel-compare" target="_blank" rel="noopener">GitHub Source & Architecture Docs</a>
  </footer>

  <script>
    let DATA = null;
    let LANG = "zh";
    let SELECTED_ID = null;

    function esc(s){return String(s??"").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");}
    function hav(a,b,c,d){const R=6371,r=Math.PI/180,dLat=(c-a)*r,dLon=(d-b)*r,x=Math.sin(dLat/2)**2+Math.cos(a*r)*Math.cos(c*r)*Math.sin(dLon/2)**2;return 2*R*Math.atan2(Math.sqrt(x),Math.sqrt(1-x));}
    function initDates(){
      const now=new Date(Date.now()+8*3600e3), tmr=new Date(now.getTime()+86400e3);
      document.getElementById("ciInput").value=now.toISOString().slice(0,10);
      document.getElementById("coInput").value=tmr.toISOString().slice(0,10);
    }

    function renderCharts(an){
      new Chart(document.getElementById("distChart"),{
        type:"bar",
        data:{labels:an.district_distribution.map(x=>x.district),datasets:[{data:an.district_distribution.map(x=>x.count),backgroundColor:"rgba(0,102,255,.8)",borderRadius:5}]},
        options:{responsive:true,maintainAspectRatio:false,plugins:{legend:{display:false}},scales:{y:{beginAtZero:true}}}
      });
      new Chart(document.getElementById("tierChart"),{
        type:"doughnut",
        data:{labels:an.tier_distribution.map(x=>x.tier),datasets:[{data:an.tier_distribution.map(x=>x.count),backgroundColor:["#0b1b3a","#0066ff","#10b981","#f59e0b"]}]},
        options:{responsive:true,maintainAspectRatio:false,plugins:{legend:{position:"right",labels:{boxWidth:10,font:{size:11}}}}}
      });
    }

    function getAnchorPoint(){
      const sub=document.getElementById("subSel").value;
      const sta=document.getElementById("staSel").value;
      if(sub && sta && DATA.subway_map[sub]){
        const found=DATA.subway_map[sub].find(x=>x.name===sta);
        if(found) return {name:sta+"站",lat:found.lat,lon:found.lon,isStation:true};
      }
      const aid=document.getElementById("anchorSel").value;
      const a=DATA.anchors.find(x=>x.id===aid)||DATA.anchors[0];
      return {name:a.name,lat:a.lat,lon:a.lon,isStation:false};
    }

    function renderList(){
      const q=document.getElementById("qInput").value.trim().toLowerCase();
      const dist=document.getElementById("distSel").value;
      const sub=document.getElementById("subSel").value;
      const sta=document.getElementById("staSel").value;
      const tier=document.getElementById("tierSel").value;
      const sort=document.getElementById("sortSel").value;
      const anchor=getAnchorPoint();

      let items=DATA.hotels.filter(h=>{
        if(q && !(h.n.toLowerCase().includes(q)||h.e.toLowerCase().includes(q)||h.d.toLowerCase().includes(q)||h.b.toLowerCase().includes(q))) return false;
        if(dist && h.d!==dist) return false;
        if(tier && h.t!==tier) return false;
        if(sub && !sta && !(h.sl||[]).includes(sub)) return false;
        return true;
      }).map(h=>({...h, dk:hav(h.la,h.lo,anchor.lat,anchor.lon)}));

      if(anchor.isStation) items=items.filter(h=>h.dk<=3.5);
      if(sort==="dist") items.sort((a,b)=>a.dk-b.dk);
      else if(sort==="rating") items.sort((a,b)=>b.r-a.r||a.dk-b.dk);
      else items.sort((a,b)=>((a.sp?.p??a.ep)-(b.sp?.p??b.ep)));

      const shown=items.slice(0,50);
      document.getElementById("metaInfo").textContent=LANG==="en"
        ? `Matched ${items.length} live-linked Beijing properties (showing top ${shown.length})`
        : `共匹配 ${items.length} 家国际可比价北京酒店（展示前 ${shown.length} 家）`;

      const list=document.getElementById("listCol");
      list.innerHTML=shown.map(h=>`
        <div class="card ${h.id===SELECTED_ID?"active":""}" data-id="${h.id}">
          <div style="min-width:0;flex:1;">
            <div class="h-name">${esc(h.n)}</div>
            ${h.e!==h.n?`<div class="h-en">${esc(h.e)}</div>`:""}
            <div class="h-geo">📍 ${esc(anchor.name)} ${h.dk.toFixed(1)} km ${h.ns?`· 🚇 ${esc(h.ns)}`:""}</div>
            <div class="tags">
              <span class="tag tag-d">${esc(h.d)}</span>
              <span class="tag tag-b">${esc(h.b)}</span>
              <span class="tag tag-t">${esc(h.t)}</span>
              <span class="tag tag-r">★ ${h.r.toFixed(1)}</span>
            </div>
          </div>
          <div class="price-col">
            <div class="price-num">¥${Math.round(h.sp?.p??h.ep)}</div>
            <div style="font-size:10px;color:${h.sp?"var(--green)":"var(--muted)"};font-weight:600;">${h.sp?esc(h.sp.s):"Ref. Tier"}</div>
          </div>
        </div>
      `).join("");

      list.querySelectorAll(".card").forEach(el=>{
        el.onclick=()=>{SELECTED_ID=Number(el.dataset.id);renderList();renderDetail(DATA.hotels.find(x=>x.id===SELECTED_ID));};
      });
      if(!SELECTED_ID && shown.length>0){SELECTED_ID=shown[0].id;renderDetail(shown[0]);list.querySelector(".card")?.classList.add("active");}
    }

    function renderDetail(h){
      if(!h) return;
      const ci=document.getElementById("ciInput").value;
      const co=document.getElementById("coInput").value;
      const kw=encodeURIComponent(h.e||h.n);
      const urls={
        booking:`https://www.booking.com/searchresults.zh-cn.html?ss=${kw}&checkin=${ci}&checkout=${co}&group_adults=2&no_rooms=1&selected_currency=CNY`,
        trip:`https://www.trip.com/hotels/list?city=1&cityName=Beijing&checkin=${ci}&checkout=${co}&keyword=${kw}&curr=CNY`,
        agoda:`https://www.agoda.com/zh-cn/search?city=16440&checkIn=${ci}&checkOut=${co}&rooms=1&adults=2&textToSearch=${kw}&currencyCode=CNY`,
        ta:`https://www.tripadvisor.com/Hotel_Review-${h.k}.html`
      };
      const isEn=LANG==="en";
      document.getElementById("detailPanel").innerHTML=`
        <h2 style="font-size:20px;">${esc(h.n)}</h2>
        ${h.e!==h.n?`<div style="font-size:13px;color:var(--muted);">${esc(h.e)}</div>`:""}
        <div class="tags" style="margin:8px 0;">
          <span class="tag tag-d">${esc(h.d)}</span>
          <span class="tag tag-b">${esc(h.b)}</span>
          <span class="tag tag-t">${esc(h.t)}</span>
          <span class="tag tag-r">★ ${h.r.toFixed(1)}</span>
        </div>
        <div class="parity-box">
          <strong>${isEn?"Direct Channel & Rate Parity Check":"多渠道直达与价格一致性核验"}</strong><br/>
          ${isEn
            ?"Click any channel below with pre-filled Beijing & stay dates to verify live tax-inclusive rates and detect rate undercutting. (Full live API backend runs locally via FastAPI + Xotelo.)"
            :"点击下方任一平台即可直达携带当前入离日期的官方页面核验实时含税价。（完整后端实时 API 抓取与 Rate Parity 诊断引擎见 GitHub 源码 FastAPI 服务。）"}
        </div>
        <div class="ota-grid">
          <div class="ota-card"><strong>Booking.com</strong><div style="font-size:12px;color:var(--sub);">${isEn?"Exact English name + stay dates":"纯净英文全名 + 入离日期搜索"}</div><a class="ota-btn" href="${urls.booking}" target="_blank" rel="noopener">${isEn?"Check Live Rate":"查看 Booking.com 实时价"}</a></div>
          <div class="ota-card"><strong>Trip.com</strong><div style="font-size:12px;color:var(--sub);">${isEn?"Ctrip International (city=1)":"携程海外版北京直达"}</div><a class="ota-btn" href="${urls.trip}" target="_blank" rel="noopener">${isEn?"Check Live Rate":"查看 Trip.com 实时价"}</a></div>
          <div class="ota-card"><strong>Agoda</strong><div style="font-size:12px;color:var(--sub);">${isEn?"Beijing (city=16440)":"Agoda 北京直达"}</div><a class="ota-btn" href="${urls.agoda}" target="_blank" rel="noopener">${isEn?"Check Live Rate":"查看 Agoda 实时价"}</a></div>
          <div class="ota-card"><strong>TripAdvisor Official</strong><div style="font-size:12px;color:var(--sub);">${isEn?"100% Exact Property ID":"100% 精确单店详情页"} (${esc(h.k)})</div><a class="ota-btn" style="background:var(--primary);" href="${urls.ta}" target="_blank" rel="noopener">${isEn?"Open Exact Property":"直达该酒店官方详情页"}</a></div>
        </div>
      `;
    }

    function applyLang(){
      const isEn=LANG==="en";
      document.getElementById("k1l").textContent=isEn?"Total Baseline Hotels":"全城基准库酒店";
      document.getElementById("k2l").textContent=isEn?"Live-Linked Properties":"国际渠道可直达门店";
      document.getElementById("k3l").textContent=isEn?"Beijing Districts":"覆盖北京行政区";
      document.getElementById("k4l").textContent=isEn?"Hotel Groups":"主流酒店集团";
      document.getElementById("c1t").textContent=isEn?"Supply Distribution by District (Top 10)":"北京 Top 10 行政区酒店供给分布 (Supply by District)";
      document.getElementById("c2t").textContent=isEn?"Property Tier Segmentation":"酒店星级/档次结构 (Tier Segmentation)";
      renderList();
      if(SELECTED_ID) renderDetail(DATA.hotels.find(x=>x.id===SELECTED_ID));
    }

    (async()=>{
      initDates();
      const res=await fetch("./data.json");
      DATA=await res.json();
      document.getElementById("kTotal").textContent=DATA.analytics.total_hotels.toLocaleString();
      document.getElementById("kLive").textContent=DATA.analytics.live_hotels.toLocaleString();
      renderCharts(DATA.analytics);

      const fill=(id,arr,gv=x=>x,gl=x=>x)=>{
        const s=document.getElementById(id);
        arr.forEach(i=>{const o=document.createElement("option");o.value=gv(i);o.textContent=gl(i);s.appendChild(o);});
      };
      fill("distSel",DATA.districts);
      fill("subSel",DATA.subway_lines);
      fill("anchorSel",DATA.anchors,x=>x.id,x=>"距: "+x.name);

      document.getElementById("subSel").onchange=()=>{
        const line=document.getElementById("subSel").value;
        const sta=document.getElementById("staSel");
        sta.innerHTML=`<option value="">${line?"全部站点 / All":"先选地铁线"}</option>`;
        sta.disabled=!line;
        if(line && DATA.subway_map[line]) DATA.subway_map[line].forEach(x=>{const o=document.createElement("option");o.value=x.name;o.textContent=x.name+"站";sta.appendChild(o);});
        renderList();
      };
      ["qInput","distSel","staSel","tierSel","sortSel","anchorSel","ciInput","coInput"].forEach(id=>{
        document.getElementById(id).addEventListener(id==="qInput"?"input":"change",()=>{
          renderList();
          if(SELECTED_ID && (id==="ciInput"||id==="coInput")) renderDetail(DATA.hotels.find(x=>x.id===SELECTED_ID));
        });
      });
      document.getElementById("resetBtn").onclick=()=>{
        document.getElementById("qInput").value="";
        ["distSel","subSel","tierSel"].forEach(id=>document.getElementById(id).value="");
        document.getElementById("staSel").innerHTML=`<option value="">先选地铁线</option>`;
        document.getElementById("staSel").disabled=true;
        renderList();
      };
      document.getElementById("langBtn").onclick=()=>{LANG=LANG==="zh"?"en":"zh";applyLang();};
      renderList();
    })();
  </script>
</body>
</html>
"""
    (DOCS_DIR / "index.html").write_text(html, encoding="utf-8")
    print("已生成 docs/index.html")


if __name__ == "__main__":
    export_data()
    write_static_html()
