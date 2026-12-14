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
  focus.id = 'preview-focus';
  $('#global-sec').after(focus);
  const switcher = el('div', 'preview-switch',
    '<button id="preview-world">World</button><button id="preview-area">Event area</button>');
  const world = switcher.firstChild, local = switcher.lastChild;
  let zoom = false, first = true, area = null;
  world.onclick = () => { zoom = false; MergedMap.redraw(); };
  local.onclick = () => { zoom = true; MergedMap.redraw(); };

  function viewport(active, sel) {
    if (first && !sel.size && !hashParams().map) {
      const scored = new Set(state.scores.filter(r => [HEADLINE_METRIC[r.event_type], "rmse_k", "csi"].includes(r.metric)
        && r.lead_time_hours === 72 && Number.isFinite(r.value)).map(r => r.event_id));
      const pick = active.find(e => !e.track && scored.has(e.id)) || active.find(e => scored.has(e.id));
      if (pick) sel.add(pick.id);
    }
    first = false;
    const event = active.find(e => sel.has(e.id));
    if (area?.id !== event?.id) {
      area = null;
      if (event?.bbox) {
        const [south, north, start, end] = event.bbox;
        const west = ((start + 180) % 360 + 360) % 360 - 180;
        const east = west + ((end - start + 360) % 360);
        const pad = Math.max(4, (north - south) * 0.35, (east - west) * 0.15);
        if (east <= 180 && east - west < 160) area = {
          id: event.id, lon: [Math.max(-180, west - pad), Math.min(180, east + pad)],
          lat: [Math.max(-90, south - pad), Math.min(90, north + pad)],
        };
      }
    }
    local.disabled = !area;
    local.setAttribute('aria-pressed', !!area && zoom);
    world.textContent = state.region === 'global' ? 'World' : 'Region';
    world.setAttribute('aria-pressed', !area || !zoom);
    return zoom ? area : null;
  }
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
      const { peakLabel, peakValue } = eventPeak(ev);
      if (peakValue) {
        const peak = el('div', 'preview-peak');
        peak.textContent = peakValue;
        peak.append(el('small', '', esc(peakLabel)));
        host.append(peak);
      }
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
    if (host === focus) host.append(el('h3', 'preview-caption', 'Forecast comparison'));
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
        button.append(el('small', '', esc(fmtDate(ev.start) + ' – ' + fmtDate(eventLastDay(ev)))));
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
    clock.append(switcher);
    const svg = $('#gm-boxes');
    const labels = document.createElementNS(svg.namespaceURI, 'g');
    labels.setAttribute('class', 'preview-labels');
    labels.setAttribute('aria-hidden', 'true');
    svg.prepend(labels);
    const names = region ? [...places] : oceans;
    if (region && COUNTRIES) {
      const path = d3.geoPath(project);
      for (const [name, , polygons] of COUNTRIES) {
        const shape = { type: 'MultiPolygon', coordinates: polygons };
        const [[x, y], [right, bottom]] = path.bounds(shape);
        if (right < 0 || x > fit.W || bottom < 0 || y > fit.H) continue;
        const line = document.createElementNS(svg.namespaceURI, 'path');
        line.setAttribute('d', path(shape));
        labels.append(line);
        if (path.area(shape) > 2000) names.push([...d3.geoCentroid(shape), name.toUpperCase()]);
      }
    }
    const occupied = [];
    for (const [lon, lat, name] of names) {
      const [x, y] = project([lon, lat]);
      if (x < 50 || y < 30 || x > fit.W - 50 || y > fit.H - 14) continue;
      const half = name.length * 3.8;
      if (x < half || x + half > fit.W || occupied.some(([a,b,w]) =>
        Math.abs(a - x) < half + w + 12 && Math.abs(b - y) < 22)) continue;
      occupied.push([x,y,half]);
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
    $('#explore').classList.toggle('preview-selected', !!ev);
    if (ev && ev !== lastEvent) {
      compare(focus, ev);
      const chosen = choices.querySelector('[aria-pressed=true]');
      if (chosen) choices.scrollLeft += chosen.getBoundingClientRect().left - choices.getBoundingClientRect().left;
    }
    lastEvent = ev;
  }
  window.EwbPreview = { viewport, frame, detail: ev => compare(detail, ev) };
})();
