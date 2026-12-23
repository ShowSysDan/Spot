/* d&b amplifier pages: draws an amp's status and channels from the JSON the
   server embeds in the page and then polls. */
(function () {
  const esc = Spot.escapeHtml;
  const num = v => (v === null || v === undefined ? '—' : Number(v).toFixed(1));

  function status(a) {
    return `<span class="amp-status is-${esc(a.status)}" title="${esc(a.status_text)}">${esc(a.status_label)}</span>`;
  }
  function detail(a) {
    const bits = [];
    if (a.status_text && a.status_text !== a.status_label) bits.push(esc(a.status_text));
    if (a.since_for && a.status !== 'ok') bits.push(`for ${esc(a.since_for)}`);
    if (!a.connected && a.last_seen) bits.push(`last seen ${esc(a.last_seen)}`);
    return bits.join(' · ');
  }
  function preset(a) {
    if (!a.preset) return '';
    return `${esc(a.preset)}${a.preset_name ? ' “' + esc(a.preset_name) + '”' : ''}${a.preset_modified ? ' (modified)' : ''}`;
  }
  // One small box per channel: its letter, coloured by the most serious thing.
  function chip(c) {
    const says = [];
    if (c.inputs) says.push(`input ${c.inputs.join(' + ') || 'none'}`);
    if (c.error) says.push(`error: ${c.error}`);
    if (c.muted) says.push('muted');
    if (c.clip) says.push('clip');
    if (c.limiting) says.push('limiting');
    if (c.signal) says.push('signal');
    if (c.level !== null) says.push(`level ${num(c.level)} dB`);
    const cls = c.error ? 'bad' : c.clip ? 'clip' : c.limiting ? 'limit' : c.signal ? 'signal' : '';
    const name = c.name ? ` ${c.name}` : '';
    return `<span class="amp-chip ${cls}${c.muted ? ' muted-ch' : ''}" title="${esc(`Channel ${c.channel}${name} — ${says.join(', ') || 'no data'}`)}">${c.channel}</span>`;
  }
  const chips = a => (a.connected ? a.channels.map(chip).join('') : '<span class="muted">—</span>');

  function flag(on, text, cls) {
    if (on === null || on === undefined) return '<span class="muted">—</span>';
    return on ? `<span class="amp-flag ${cls}">${text}</span>` : '<span class="muted">no</span>';
  }
  function inputs(c) {
    if (!c.inputs) return '<span class="muted">—</span>';
    if (!c.inputs.length) return '<span class="amp-flag warn">none</span>';
    const kind = { A: 'Analog', D: 'Digital', DT: 'Dante', M: 'Milan' };
    return c.inputs.map(i => `<span title="${kind[i.slice(0, -1)]} input ${i.slice(-1)}">${esc(i)}</span>`).join(' + ');
  }
  function channelRow(c) {
    const muted = c.muted === null || c.muted === undefined ? '<span class="muted">—</span>'
      : c.muted ? '<span class="amp-flag warn">muted</span>' : '<span class="muted">open</span>';
    return `<tr><td><strong>${c.channel}</strong></td><td>${c.name ? esc(c.name) : '<span class="muted">—</span>'}</td>` +
      `<td>${inputs(c)}</td><td>${muted}</td><td class="num">${num(c.gain)}</td><td class="num">${num(c.level)}</td>` +
      `<td>${flag(c.signal, 'signal', 'good')}</td><td>${flag(c.limiting, 'limiting', 'warn')}</td>` +
      `<td>${flag(c.clip, 'CLIP', 'bad')}</td>` +
      `<td>${c.error ? `<span class="amp-flag bad">${esc(c.error)}</span>` : '<span class="muted">none</span>'}</td></tr>`;
  }
  window.SpotAmps = { status, detail, preset, chips, channelRow };
})();
