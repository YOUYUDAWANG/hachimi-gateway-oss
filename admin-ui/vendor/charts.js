// HGE 2.0 Interactive Visualization Engine (Apache ECharts 5 + Universal Transition)
// Zero inline styles; adapts automatically to pure-white light & warm-black dark themes.
(function (global) {
  'use strict';

  const instances = new Map();
  let resizeTimer = 0;

  function theme() {
    const dark = Boolean(global.matchMedia?.('(prefers-color-scheme: dark)')?.matches);
    return {
      dark,
      // Low-saturation calm editorial tones (harmonizes with pure white & warm black, never harsh neon)
      colors: dark
        ? ['#476b8a', '#3f6e62', '#8f6942', '#8c5252', '#685985', '#446d7d', '#63625c', '#7d5d47']
        : ['#46637f', '#4c756a', '#a87c4f', '#9e5c5c', '#6e6087', '#4b7485', '#6b6d6b', '#8f6b53'],
      surface: dark ? '#111110' : '#ffffff',
      surface2: dark ? '#1b1b19' : '#f4f4f5',
      ink: dark ? '#f4f4f2' : '#18181b',
      muted: dark ? '#8e8e88' : '#71717a',
      line: dark ? '#272724' : '#e4e4e7',
      tipBg: dark ? '#1f1f1c' : '#18181b',
      tipBorder: dark ? '#34342f' : '#27272a',
      hm: dark
        ? ['#1d1d1a', '#243647', '#304a61', '#3d607d', '#547fa3']
        : ['#f1f4f7', '#d8e3ec', '#adc3d6', '#799bb8', '#46637f'],
      anim: !global.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches
    };
  }

  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function compact(n) {
    return new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 1 }).format(n || 0);
  }

  function num(n) {
    return Number(n || 0).toLocaleString('zh-CN');
  }

  function money(n) {
    return Number.isFinite(n) ? (n > 0 && n < 0.005 ? '< $0.01' : '$' + n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })) : '—';
  }

  function truncate(s, max = 16) {
    const str = String(s || '').trim();
    return str.length > max ? str.slice(0, max - 1) + '…' : str;
  }

  function disposeAll() {
    for (const inst of instances.values()) {
      try { inst.dispose(); } catch {}
    }
    instances.clear();
  }

  function mount(id) {
    if (typeof global.echarts === 'undefined') return null;
    const el = document.getElementById(id);
    if (!el) return null;
    const existing = instances.get(id);
    if (existing && existing.getDom() === el) return existing;
    if (existing) { try { existing.dispose(); } catch {} }
    const inst = global.echarts.init(el, null, { renderer: 'canvas' });
    instances.set(id, inst);
    return inst;
  }

  function tipBox(th) {
    return {
      backgroundColor: th.tipBg,
      borderColor: th.tipBorder,
      borderWidth: 1,
      padding: [8, 12],
      textStyle: { color: '#fafafa', fontSize: 12, lineHeight: 19 }
    };
  }

  // Interactive Drill-Down Chart: morphs seamlessly between Treemap <-> Sunburst via universalTransition
  function renderHierarchy(domId, { nodes = [], mode = 'treemap', metric = 'tokens', onSelect }) {
    const chart = mount(domId);
    if (!chart || !nodes.length) return;
    const th = theme();
    const isCost = metric === 'cost', isReq = metric === 'requests';
    const valOf = n => isCost ? Number((n.estimated_usd || 0).toFixed(4)) : isReq ? (n.requests || 0) : (n.tokens || 0);
    const fmtVal = v => isCost ? money(v) : isReq ? `${num(Math.round(v))} 次` : compact(v);
    const total = Math.max(1e-9, nodes.reduce((s, n) => s + Math.max(0, valOf(n)), 0));

    const data = nodes.map((n, idx) => {
      const v = Math.max(0, valOf(n));
      const c = th.colors[idx % th.colors.length];
      return {
        id: n.id,
        name: n.label,
        value: v,
        raw: n,
        itemStyle: { color: c }
      };
    }).filter(d => d.value > 0);

    if (!data.length) return;

    const commonTooltip = {
      ...tipBox(th),
      trigger: 'item',
      formatter: p => {
        const n = p.data?.raw;
        if (!n) return '';
        const pctStr = ((p.value / total) * 100).toFixed(1);
        const hint = n.drillable ? '<br/><span style="opacity:.7">点击进入下一级详情 →</span>' : '';
        const netStr = Number.isFinite(n.net_tokens) ? ` · 净消耗 <b>${compact(n.net_tokens)}</b>` : '';
        return `<strong>${esc(n.label)}</strong>` +
          (n.badge ? ` · ${esc(n.badge)}` : '') +
          `<br/>总消耗 <b>${compact(n.tokens)}</b> (${pctStr}%)${netStr}` +
          `<br/><b>${num(n.requests)}</b> 次` +
          (n.estimated_usd != null ? ` · <b>${money(n.estimated_usd)}</b>` : '') +
          hint;
      }
    };

    const series = mode === 'sunburst' ? [{
      id: 'hg-hierarchy',
      type: 'sunburst',
      radius: ['28%', '88%'],
      center: ['50%', '52%'],
      universalTransition: { enabled: true, divideShape: 'clone' },
      sort: 'desc',
      itemStyle: { borderRadius: 6, borderWidth: 2, borderColor: th.surface },
      label: {
        show: true,
        minAngle: 20,
        color: '#ffffff',
        fontSize: 12,
        fontWeight: 500,
        rotate: 0,
        formatter: p => {
          const share = (p.value / total) * 100;
          return share >= 7 ? `${truncate(p.name, 10)}\n${share.toFixed(0)}%` : '';
        }
      },
      emphasis: { focus: 'ancestor' },
      data
    }] : [{
      id: 'hg-hierarchy',
      type: 'treemap',
      left: 0, right: 0, top: 0, bottom: 0,
      roam: false,
      nodeClick: false,
      breadcrumb: { show: false },
      universalTransition: { enabled: true, divideShape: 'clone' },
      itemStyle: {
        borderRadius: 8,
        gapWidth: 4,
        borderColor: th.surface
      },
      label: {
        show: true,
        position: 'insideTopLeft',
        padding: [10, 12],
        color: '#ffffff',
        formatter: p => {
          const share = (p.value / total) * 100;
          if (share < 2.2) return '';
          const n = p.data?.raw;
          const arrow = n?.drillable ? ' ↗' : '';
          if (share < 6) return `{sm|${truncate(p.name, 10)}}`;
          return `{title|${truncate(p.name, 16)}${arrow}}\n{val|${fmtVal(p.value)} · ${share.toFixed(1)}%}`;
        },
        rich: {
          title: { fontSize: 14, fontWeight: 600, color: '#ffffff', lineHeight: 22 },
          val: { fontSize: 12, fontWeight: 400, color: 'rgba(255,255,255,0.86)', lineHeight: 18 },
          sm: { fontSize: 11.5, fontWeight: 600, color: '#ffffff' }
        }
      },
      emphasis: { itemStyle: { opacity: 0.92 } },
      data
    }];

    chart.setOption({
      animation: th.anim,
      animationDuration: 360,
      animationDurationUpdate: 420,
      animationEasingUpdate: 'cubicInOut',
      tooltip: commonTooltip,
      series
    }, true);

    chart.off('click');
    chart.on('click', p => {
      const n = p.data?.raw;
      if (n && n.drillable && typeof onSelect === 'function') onSelect(n);
    });
  }

  function renderTrend(domId, d, metric = 'tokens', stackBy = 'agent') {
    const series = d.series || [];
    const chart = mount(domId);
    if (!chart || !series.length) return;
    const th = theme();
    const isCost = metric === 'cost', isReq = metric === 'requests';
    const valOf = s => isCost ? Number((s.estimated_usd || 0).toFixed(4)) : isReq ? (s.requests || 0) : (s.tokens || 0);
    const clock = at => new Date(at).toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit' });
    const labels = series.map(s => d.bucket_mode === 'hour' ? clock(Number(s.bucket)) : String(s.bucket).slice(5));
    const accent = th.colors[0];
    const hasZoom = series.length > 24;

    const totals = series.map(valOf);
    const nonZero = totals.filter(v => v > 0);
    const avgVal = nonZero.length ? totals.reduce((a, b) => a + b, 0) / totals.length : 0;

    // Weekend subtle shading when bucket_mode === 'day'
    const weekendAreas = [];
    if (d.bucket_mode !== 'hour') {
      series.forEach((s, idx) => {
        const dt = new Date(String(s.bucket) + 'T00:00:00');
        const wd = dt.getDay();
        if (wd === 0 || wd === 6) {
          weekendAreas.push([{ xAxis: idx }, { xAxis: idx }]);
        }
      });
    }

    let chartSeries = [];
    let showLegend = false;
    const canStack = !isCost && !isReq;

    if (canStack && stackBy === 'mix') {
      showLegend = true;
      const mixDefs = [
        { key: 'uncached_input', name: '未缓存输入', color: th.dark ? '#5c8ab5' : '#46637f' },
        { key: 'cache_write', name: '缓存写入', color: th.dark ? '#c99259' : '#a87c4f' },
        { key: 'cache_read', name: '缓存读取', color: th.dark ? '#54a889' : '#4c756a' },
        { key: 'output', name: '有效输出', color: th.dark ? '#9583b5' : '#6e6087' },
      ];
      chartSeries = mixDefs.map((def, idx) => ({
        name: def.name,
        type: 'bar',
        stack: 'total',
        barMaxWidth: 24,
        itemStyle: { color: def.color, borderRadius: idx === mixDefs.length - 1 ? [3, 3, 0, 0] : [0, 0, 0, 0] },
        data: series.map(s => Math.max(0, Number(s[def.key] || 0)))
      }));
    } else if (canStack && (stackBy === 'agent' || stackBy === 'provider')) {
      const mapField = stackBy === 'agent' ? 'by_agent' : 'by_provider';
      const totalsByKey = new Map();
      for (const s of series) {
        const m = s[mapField] || {};
        for (const [k, v] of Object.entries(m)) {
          totalsByKey.set(k, (totalsByKey.get(k) || 0) + (Number(v) || 0));
        }
      }
      const ranked = [...totalsByKey.entries()].sort((a, b) => b[1] - a[1]);
      if (ranked.length > 0) {
        showLegend = true;
        const topKeys = ranked.slice(0, 5).map(([k]) => k);
        const hasOther = ranked.length > 5;
        const cats = hasOther ? [...topKeys, '其他'] : topKeys;
        chartSeries = cats.map((cat, idx) => ({
          name: cat,
          type: 'bar',
          stack: 'total',
          barMaxWidth: 24,
          itemStyle: {
            color: cat === '其他' ? th.muted : th.colors[idx % th.colors.length],
            borderRadius: idx === cats.length - 1 ? [3, 3, 0, 0] : [0, 0, 0, 0]
          },
          data: series.map(s => {
            const m = s[mapField] || {};
            if (cat !== '其他') return Math.max(0, Number(m[cat] || 0));
            let rest = 0;
            for (const [k, v] of Object.entries(m)) {
              if (!topKeys.includes(k)) rest += Number(v) || 0;
            }
            return Math.max(0, rest);
          })
        }));
      }
    }

    if (!chartSeries.length) {
      chartSeries = [{
        name: isCost ? '费用' : isReq ? '调用' : 'Token',
        type: 'bar',
        barMaxWidth: 24,
        itemStyle: { color: accent, borderRadius: [3, 3, 0, 0] },
        data: totals
      }];
    }

    if (avgVal > 0 && chartSeries.length) {
      chartSeries[0].markLine = {
        symbol: 'none',
        silent: true,
        lineStyle: { color: th.muted, type: 'dashed', width: 1, opacity: 0.7 },
        label: { show: false },
        data: [{ yAxis: avgVal }]
      };
      if (weekendAreas.length) {
        chartSeries[0].markArea = {
          silent: true,
          itemStyle: { color: th.dark ? 'rgba(255,255,255,0.025)' : 'rgba(0,0,0,0.025)' },
          data: weekendAreas
        };
      }
    }

    chart.setOption({
      animation: th.anim,
      animationDuration: 280,
      legend: showLegend ? {
        type: 'scroll',
        top: 0,
        right: 4,
        icon: 'circle',
        itemWidth: 8,
        itemHeight: 8,
        itemGap: 12,
        textStyle: { color: th.muted, fontSize: 11 },
        pageTextStyle: { color: th.muted, fontSize: 11 },
        pageIconColor: th.muted,
        pageIconInactiveColor: th.line,
        pageIconSize: 10
      } : { show: false },
      grid: { left: 50, right: 12, top: showLegend ? 32 : 16, bottom: hasZoom ? 48 : 26 },
      tooltip: {
        ...tipBox(th),
        trigger: 'axis',
        axisPointer: { type: 'shadow', shadowStyle: { color: th.dark ? 'rgba(255,255,255,0.04)' : 'rgba(0,0,0,0.035)' } },
        formatter: items => {
          const idx = items?.[0]?.dataIndex ?? 0;
          const s = series[idx];
          if (!s) return '';
          const title = d.bucket_mode === 'hour' ? clock(Number(s.bucket)) : String(s.bucket);
          const lines = [
            `<strong>${esc(title)}</strong>`,
            `总计 <b>${compact(s.tokens)}</b> · <b>${num(s.requests)}</b> 次` + (s.estimated_usd != null ? ` · <b>${money(s.estimated_usd)}</b>` : '')
          ];
          const nonZeroItems = (items || []).filter(it => Number(it.value) > 0).sort((a, b) => Number(b.value) - Number(a.value)).slice(0, 6);
          if (nonZeroItems.length > 1 || (nonZeroItems.length === 1 && showLegend)) {
            for (const it of nonZeroItems) {
              const fmt = isCost ? money(it.value) : isReq ? `${num(it.value)} 次` : compact(it.value);
              lines.push(`${it.marker} ${esc(it.seriesName)}：<b>${fmt}</b>`);
            }
          }
          return lines.join('<br/>');
        }
      },
      xAxis: {
        type: 'category',
        data: labels,
        axisLine: { lineStyle: { color: th.line } },
        axisTick: { show: false },
        axisLabel: { color: th.muted, fontSize: 11 }
      },
      yAxis: {
        type: 'value',
        splitNumber: 4,
        splitLine: { lineStyle: { color: th.line, type: 'dashed' } },
        axisLabel: { color: th.muted, fontSize: 11, formatter: v => isCost ? '$' + Number(v).toFixed(v < 10 ? 1 : 0) : compact(v) }
      },
      dataZoom: hasZoom ? [
        { type: 'inside', start: Math.max(0, 100 - Math.round(2800 / series.length)), end: 100 },
        {
          type: 'slider', height: 14, bottom: 4, borderColor: 'transparent',
          backgroundColor: th.surface2, fillerColor: th.dark ? 'rgba(96,165,250,0.22)' : 'rgba(37,99,235,0.14)',
          handleStyle: { color: accent, borderColor: accent }, textStyle: { color: th.muted, fontSize: 10 }
        }
      ] : [],
      series: chartSeries
    }, true);
  }

  function renderHeatmap(domId, d) {
    const days = d.heatmap?.days || [];
    const chart = mount(domId);
    if (!chart || !days.length) return;
    const th = theme();
    const byDate = new Map(days.map(c => [c.date, c]));
    chart.setOption({
      animation: th.anim,
      animationDuration: 260,
      tooltip: {
        ...tipBox(th),
        formatter: p => {
          const c = byDate.get(p.value?.[0]);
          if (!c) return '';
          return `<strong>${esc(c.date)}</strong><br/>总消耗 <b>${compact(c.tokens)}</b> · <b>${num(c.requests)}</b> 次`;
        }
      },
      visualMap: {
        show: false,
        type: 'piecewise',
        pieces: [0, 1, 2, 3, 4].map(v => ({ value: v, color: th.hm[v] }))
      },
      calendar: {
        top: 26, left: 32, right: 12, bottom: 8,
        cellSize: ['auto', 16],
        range: [days[0].date, days[days.length - 1].date],
        splitLine: { show: false },
        yearLabel: { show: false },
        monthLabel: { color: th.muted, fontSize: 11, nameMap: 'ZH' },
        dayLabel: { firstDay: 1, color: th.muted, fontSize: 10, nameMap: ['日', '一', '', '三', '', '五', ''] },
        itemStyle: { borderWidth: 3, borderColor: th.surface, borderRadius: 3 }
      },
      series: [{
        type: 'heatmap',
        coordinateSystem: 'calendar',
        emphasis: { itemStyle: { borderColor: th.colors[0], borderWidth: 1.5 } },
        data: days.map(c => [c.date, c.level || 0])
      }]
    }, true);
  }

  function renderRhythm(domId, d, highlight = []) {
    const rhythm = d.hourly_rhythm || [];
    const chart = mount(domId);
    if (!chart || !rhythm.length) return;
    const th = theme();
    chart.setOption({
      animation: th.anim,
      animationDuration: 300,
      grid: { left: 54, right: 14, top: 14, bottom: 26 },
      tooltip: {
        ...tipBox(th),
        trigger: 'axis',
        formatter: items => {
          const r = rhythm[items?.[0]?.dataIndex ?? 0];
          if (!r) return '';
          const h = String(r.hour).padStart(2, '0');
          return `<strong>${h}:00 – ${h}:59</strong><br/>总消耗 <b>${compact(r.tokens)}</b> · <b>${num(r.requests)}</b> 次`;
        }
      },
      xAxis: {
        type: 'category',
        data: rhythm.map(r => String(r.hour).padStart(2, '0')),
        axisLine: { lineStyle: { color: th.line } },
        axisTick: { show: false },
        axisLabel: { color: th.muted, fontSize: 11, interval: 5, formatter: v => v + '时' }
      },
      yAxis: {
        type: 'value',
        splitNumber: 3,
        splitLine: { lineStyle: { color: th.line, type: 'dashed' } },
        axisLabel: { color: th.muted, fontSize: 11, formatter: v => compact(v) }
      },
      series: [{
        type: 'bar',
        barMaxWidth: 16,
        data: rhythm.map(r => ({
          value: r.tokens || 0,
          itemStyle: {
            color: highlight.includes(r.hour) ? th.colors[0] : th.hm[1],
            borderRadius: [3, 3, 0, 0]
          }
        }))
      }]
    }, true);
  }

  function renderSankey(domId, d, onSelectProvider) {
    const rawFlows = (d.flows || []).slice(0, 24);
    const chart = mount(domId);
    if (!chart || !rawFlows.length) return;
    const th = theme();
    const lTot = new Map(), rTot = new Map();
    for (const f of rawFlows) {
      lTot.set(f.provider_id, (lTot.get(f.provider_id) || 0) + (f.tokens || 0));
      rTot.set(f.agent_id, (rTot.get(f.agent_id) || 0) + (f.tokens || 0));
    }
    const keepL = new Set([...lTot.entries()].sort((a, b) => b[1] - a[1]).slice(0, 7).map(x => x[0]));
    const keepR = new Set([...rTot.entries()].sort((a, b) => b[1] - a[1]).slice(0, 9).map(x => x[0]));
    const flows = rawFlows.filter(f => keepL.has(f.provider_id) && keepR.has(f.agent_id));
    if (!flows.length) return;

    const leftNodes = new Map(), rightNodes = new Map();
    const totalFlow = Math.max(1, flows.reduce((s, f) => s + (f.tokens || 0), 0));
    flows.forEach(f => {
      if (!leftNodes.has(f.provider_id)) leftNodes.set(f.provider_id, f.provider_label);
      if (!rightNodes.has(f.agent_id)) rightNodes.set(f.agent_id, f.agent_label);
    });
    const nodes = [];
    let idx = 0;
    for (const [pid, label] of leftNodes) {
      nodes.push({
        name: `P:${pid}`, displayLabel: label, providerId: pid, depth: 0,
        itemStyle: { color: th.colors[idx++ % th.colors.length], borderRadius: 3 },
        label: { position: 'right', align: 'left' }
      });
    }
    for (const [aid, label] of rightNodes) {
      nodes.push({
        name: `A:${aid}`, displayLabel: label, depth: 1,
        itemStyle: { color: th.dark ? '#52524e' : '#71717a', borderRadius: 3 },
        label: { position: 'right', align: 'left' }
      });
    }
    const links = flows.map(f => ({
      source: `P:${f.provider_id}`, target: `A:${f.agent_id}`, value: f.tokens,
      providerLabel: f.provider_label, agentLabel: f.agent_label, requests: f.requests, costUsd: f.cost_usd
    }));

    chart.setOption({
      animation: th.anim,
      animationDuration: 360,
      tooltip: {
        ...tipBox(th),
        trigger: 'item',
        formatter: p => {
          if (p.dataType === 'edge') {
            const e = p.data;
            return `<strong>${esc(e.providerLabel)} → ${esc(e.agentLabel)}</strong><br/>` +
              `<b>${compact(e.value)}</b> (${((e.value / totalFlow) * 100).toFixed(1)}%) · <b>${num(e.requests)}</b> 次` +
              (e.costUsd ? ` · <b>${money(e.costUsd)}</b>` : '');
          }
          const n = p.data;
          return `<strong>${esc(n.displayLabel || n.name)}</strong><br/>合计 <b>${compact(p.value)}</b>` +
            (n.providerId ? '<br/><span style="opacity:.7">点击进入该平台二级详情 →</span>' : '');
        }
      },
      series: [{
        type: 'sankey',
        left: 10, right: 164, top: 10, bottom: 10,
        nodeWidth: 12, nodeGap: 14, draggable: false,
        emphasis: { focus: 'adjacency' },
        lineStyle: { color: 'gradient', curveness: 0.48, opacity: th.dark ? 0.34 : 0.24 },
        label: { color: th.ink, fontSize: 12, fontWeight: 500, formatter: p => truncate(p.data?.displayLabel || p.name, 16) },
        data: nodes,
        links
      }]
    }, true);

    chart.off('click');
    chart.on('click', p => {
      if (p.dataType === 'node' && p.data?.providerId && typeof onSelectProvider === 'function') {
        onSelectProvider(p.data.providerId, p.data.displayLabel);
      }
    });
  }

  global.HGCharts = {
    theme, disposeAll, mount, tipBox,
    renderHierarchy, renderTrend, renderHeatmap, renderRhythm, renderSankey
  };

  global.addEventListener?.('resize', () => {
    if (!instances.size) return;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      for (const inst of instances.values()) {
        try { inst.resize(); } catch {}
      }
    }, 100);
  });
})(typeof window !== 'undefined' ? window : globalThis);
