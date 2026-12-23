'use strict';
const PAIR_VERDICT = {consistent:'Fits one event', undetermined:'Undetermined', inconsistent:'Does not fit'};

function pairingCandidate(c) {
  const checks = c.checks.map(k => `<li><strong>${escapeHtml(k.records[0])}</strong> (end ${escapeHtml(k.ends[0])}) and <strong>${escapeHtml(k.records[1])}</strong> (end ${escapeHtml(k.ends[1])}), ${escapeHtml(k.relation)}: ${escapeHtml(PAIR_VERDICT[k.verdict])}<ul>${k.reasons.map(r => `<li class="field-help">${escapeHtml(r)}</li>`).join('')}</ul></li>`).join('');
  const accept = c.verdict === 'consistent' ? '' : `<label class="field-help"><input type="checkbox" data-pair-accept="${c.incident_id}"> I have checked these are the same event; the evidence does not settle it</label>`;
  return `<section class="pair-candidate"><h3><a href="#incident/${c.incident_id}">${escapeHtml(c.name)}</a> <span class="badge ${c.verdict === 'consistent' ? 'completed' : 'needs_review'}">${escapeHtml(PAIR_VERDICT[c.verdict])}</span></h3><details${c.verdict === 'consistent' ? '' : ' open'}><summary>Evidence</summary><ul>${checks}</ul></details>${accept}<button class="button" type="button" data-pair="${c.incident_id}" data-revision="${c.revision}">Pair with this incident</button></section>`;
}

function pairingPanel(p) {
  if (p.merged_into) return `<div class="hint">These records were paired into <a href="#incident/${p.merged_into}">another incident</a>, which holds the combined report.</div>`;
  const joined = p.merged_from.map(m => `<p>Paired with <a href="#incident/${m.source_id}">${escapeHtml(m.name)}</a> on ${date(m.at)}. <button class="button quiet" type="button" data-unpair="${m.source_id}">Separate</button></p>`).join('');
  if (!p.candidates.length && !joined && !p.records.length) return '';
  const title = {unique:'Likely records of the same fault', ambiguous:'Several incidents could be this fault'}[p.status] || (p.candidates.length ? 'Possible records of the same fault' : 'Records from the other end');
  const unplaced = p.unplaced.length ? `<details><summary>Records not compared (${p.unplaced.length})</summary><ul>${p.unplaced.map(u => `<li class="field-help">${escapeHtml(u.name)}: ${escapeHtml(u.reason)}</li>`).join('')}</ul></details>` : '';
  return `<div class="panel detail-section"><h2>${title}</h2><p>${escapeHtml(p.reason)}</p>${joined}${p.candidates.map(pairingCandidate).join('')}${unplaced}</div>`;
}

async function mountPairing(row) {
  const root = $('pairing-panel');
  if (!root || ['queued','running'].includes(row.state)) return;
  const id = row.incident_id, p = await api(`/api/incidents/${id}/pairing`);
  if (!root.isConnected) return;
  root.innerHTML = pairingPanel(p);
  const act = async (button, call) => {
    notice(); button.disabled = true;
    try { await call(); location.hash = `incident/${id}`; await detail(id); }
    catch (error) { button.disabled = false; notice(error.message); }
  };
  root.querySelectorAll('[data-pair]').forEach(b => b.onclick = () => act(b, () => {
    const box = root.querySelector(`[data-pair-accept="${b.dataset.pair}"]`);
    return api(`/api/incidents/${id}/pairing`, jsonPost({revision:row.number, other_id:b.dataset.pair,
      other_revision:Number(b.dataset.revision), accept_undetermined:Boolean(box?.checked)}));
  }));
  root.querySelectorAll('[data-unpair]').forEach(b => b.onclick = () => act(b, () =>
    api(`/api/incidents/${id}/pairing/${b.dataset.unpair}?revision=${row.number}`, {method:'DELETE'})));
}
