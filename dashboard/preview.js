/* Opt-in presentation for the existing dashboard and its current snapshot. */
(() => {
  document.title = 'Preview · ' + document.title;
  const banner = el('div', 'preview-line preview-banner',
    '<b>EWB Live · Preview</b><a href="./">Main dashboard</a>');
  $('.content').prepend(banner);
  const clock = el('div', 'preview-line preview-clock');
  const key = el('div', 'preview-key',
    '<span>▦ Detector cells</span><span>┄ Event bounds</span><span>━ Selected event</span>' +
    '<span>● Storm position</span><span>Scores cover the whole event</span>');
  const focus = el('div', 'preview-panel');
  const detail = el('div', 'preview-panel');
  detail.id = 'preview-detail';
  clock.hidden = key.hidden = focus.hidden = true;
  $('#raw-map-wrap').before(clock);
  $('#raw-map-wrap').after(key);
  const choices = el('div');
  choices.id = 'preview-events';
  choices.hidden = true;
  choices.setAttribute('aria-label', 'Events at the displayed time');
  key.after(choices);
  $('.timeline').after(focus);
  $('#detail-viz').before(detail);

  function compare(host, ev) {
    host.replaceChildren();
    const title = el('strong');
    title.textContent = host === detail ? 'Forecast comparison' : eventName(ev);
    const header = el('div', 'preview-line');
    header.append(title);
    host.append(header);
    if (host === focus) {
      const dates = el('small');
      dates.textContent = fmtDate(ev.start) + ' – ' + fmtDate(eventLastDay(ev));
      host.append(dates);
    }
    if (host === focus) {
      const open = el('button', 'mini', 'Open event →');
      open.onclick = () => selectEvent(ev.id, true);
      header.append(open);
    }
    const all = state.scores.filter(r => r.event_id === ev.id && Number.isFinite(r.value)
      && Number.isFinite(r.lead_time_hours) && r.lead_time_hours > 0);
    const metric = [HEADLINE_METRIC[ev.event_type], 'rmse_k', 'csi']
      .find(m => all.some(r => r.metric === m));
    const rows = metric ? all.filter(r => r.metric === metric) : [];
    if (!rows.length) {
      host.append(el('p', '', 'No forecast scores by lead time for this event in this snapshot.'));
      return;
    }
    const meta = metricMeta(metric);
    const leads = [...new Set(rows.map(r => r.lead_time_hours))].sort((a, b) => a - b);
    const lead = el('select');
    lead.setAttribute('aria-label', 'Forecast comparison lead time');
    for (const h of leads) lead.add(new Option(h + ' hours', h));
    lead.value = String(leads.includes(72) ? 72 : leads[0]);
    const controls = el('div', 'preview-line');
    controls.append(meta.label + (meta.units ? ' (' + meta.units + ')' : '') +
      (meta.higher_is_better ? ' · Higher is better' : ' · Lower is better'), lead);
    const result = el('div');
    host.append(controls, result);
    function update() {
      result.replaceChildren();
      const h = Number(lead.value);
      const missed = new Set(all.filter(r => r.metric === 'TrackMiss' && r.lead_time_hours === h
        && r.value > MISS_GREY).map(r => r.model));
      const ranked = rows.filter(r => r.lead_time_hours === h && !missed.has(r.model))
        .sort((a, b) => meta.higher_is_better ? b.value - a.value : a.value - b.value);
      if (missed.size) result.append('Models missing more than half the track samples are excluded.');
      if (!ranked.length) return;
      const best = ranked[0];
      const base = ranked.find(r => r.model === state.baseline);
      const rel = relSkill(best.value, base?.value, metric);
      const sentence = el('p');
      const winners = ranked.filter(r => r.value === best.value).map(r => displayModelName(r.model));
      sentence.textContent = ranked.length === 1 ? 'Only one model has a score at this lead.'
        : winners.join(', ') + (winners.length > 1 ? ' tied for the best' : ' had the best') +
          ' score at ' + h + ' hours' + (rel >= 0.05 ? ', ' + rel.toFixed(1) + '% ' +
          (meta.higher_is_better ? 'above ' : 'below ') + displayModelName(state.baseline) : '') + '.';
      result.append(sentence);
      const max = Math.max(...ranked.map(r => r.value));
      for (const row of ranked) {
        const line = el('div', 'preview-row');
        const bar = el('div', row === base ? 'preview-bar baseline' : 'preview-bar');
        bar.style.width = (max ? 100 * row.value / max : 0) + '%';
        const track = el('div');
        track.append(bar);
        line.append(displayModelName(row.model), track, row.value.toFixed(3));
        result.append(line);
      }
    }
    lead.onchange = update;
    update();
  }

  const oceans = [[-39, 13, 'Atlantic'], [-144, -20, 'Pacific'], [78, -25, 'Indian Ocean']];
  const places = [[-3.7, 40.4, 'Madrid'], [2.35, 48.85, 'Paris'], [21, 52, 'Warsaw'],
    [-118.24, 34.05, 'Los Angeles'], [-104.99, 39.74, 'Denver'], [-87.63, 41.88, 'Chicago']];
  let lastEvent;
  let lastChoices;
  function renderChoices(active, sel) {
    const events = active.map(id => state.events.find(e => e.id === id)).filter(Boolean);
    if (lastChoices?.length !== events.length || events.some((ev, i) => ev !== lastChoices[i])) {
      choices.replaceChildren();
      choices.hidden = !events.length;
      for (const ev of events) {
        const button = el('button');
        button.textContent = eventName(ev);
        button.onclick = () => MergedMap.select(ev.id);
        choices.append(button);
      }
      lastChoices = events;
    }
    events.forEach((ev, i) => choices.children[i].setAttribute('aria-pressed', sel.includes(ev.id)));
  }
  function frame(project, fit, region, { active, sel }) {
    if (!fit) return;
    clock.hidden = key.hidden = false;
    $('#gm-count').textContent = $('#gm-count').textContent.replace(/ events? ·/, ' on the timeline ·');
    clock.replaceChildren($('#raw-readout').textContent.replace('Valid time: ', ''),
      el('b', '', active.length + ' active ' + (active.length === 1 ? 'event' : 'events')));
    const svg = $('#gm-boxes');
    const labels = document.createElementNS(svg.namespaceURI, 'g');
    labels.setAttribute('class', 'preview-labels');
    labels.setAttribute('aria-hidden', 'true');
    svg.prepend(labels);
    for (const [lon, lat, name] of region ? places : oceans) {
      const [x, y] = project([lon, lat]);
      if (x < 50 || y < 30 || x > fit.W - 50 || y > fit.H - 14) continue;
      const text = document.createElementNS(svg.namespaceURI, 'text');
      text.setAttribute('x', x);
      text.setAttribute('y', y);
      text.textContent = name;
      labels.append(text);
    }
    renderChoices(active, sel);
    const id = sel.filter(id => active.includes(id)).at(-1);
    const ev = id && state.events.find(e => e.id === id);
    focus.hidden = !ev;
    if (ev && ev !== lastEvent) compare(focus, ev);
    lastEvent = ev;
  }
  window.EwbPreview = { frame, detail: ev => compare(detail, ev) };
})();
