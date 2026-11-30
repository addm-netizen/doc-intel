// AO · Analyse v2 — Assembler (n8n Code node logic, pure: no n8n globals).
// Analyste output + Lots/BPU batch outputs + Router output -> result (contract 1.0, same keys
// as v1), the HTML result page (v1's page), and rows for AO Lots / AO BPU Lines.
// Adapted from v1-assembler.js: the two table reads are replaced by the merged batch outputs.

const arr = (v) => (Array.isArray(v) ? v : v ? [v] : []);
// Closes the brackets a model left unbalanced: a wrong closer (']' forgotten before '}'),
// or a reply cut off before the end. Text inside strings is left untouched.
function repairJson(s) {
  const out = [];
  const stack = [];
  let inStr = false;
  let esc = false;
  for (const c of s) {
    if (inStr) {
      out.push(c);
      if (esc) esc = false;
      else if (c === '\\') esc = true;
      else if (c === '"') inStr = false;
      continue;
    }
    if (c === '"') inStr = true;
    else if (c === '{' || c === '[') stack.push(c === '{' ? '}' : ']');
    else if (c === '}' || c === ']') {
      if (!stack.includes(c)) continue; // stray closer
      while (stack[stack.length - 1] !== c) out.push(stack.pop());
      stack.pop();
    }
    out.push(c);
  }
  let text = out.join('');
  if (inStr) text += '"';
  return text.replace(/,\s*$/, '') + stack.reverse().join('');
}

// Text answer -> { value, repaired }. Fenced or wrapped JSON is accepted.
function parseText(raw) {
  raw = String(raw || '');
  const start = raw.indexOf('{');
  if (start < 0) throw new Error('no JSON object');
  const strict = raw.slice(start, raw.lastIndexOf('}') + 1);
  try {
    return { value: JSON.parse(strict), repaired: false };
  } catch (err) {
    // the whole tail first (keeps a reply cut off at the end), then up to the last }
    for (const candidate of [raw.slice(start).replace(/\s*`{3}\s*$/, ''), strict]) {
      try {
        return { value: JSON.parse(repairJson(candidate)), repaired: true };
      } catch (e) {
        // try the next candidate
      }
    }
    throw err;
  }
}
const errText = (e) => (typeof e === 'string' ? e : (e && (e.message || e.description)) || JSON.stringify(e));

// One Message-an-Agent item -> { ok, value, repaired | error }.
function agentValue(json) {
  json = json || {};
  if (json.error) return { ok: false, error: errText(json.error) };
  if (json.structuredOutput && typeof json.structuredOutput === 'object') return { ok: true, value: json.structuredOutput };
  try {
    return { ok: true, ...parseText(json.text || json.output) };
  } catch (err) {
    return { ok: false, error: `réponse illisible : ${String(json.text || '').slice(0, 200)}` };
  }
}

const blank = (v) => v === undefined || v === null || v === '' || (Array.isArray(v) && !v.length);
const splitList = (v) => (typeof v === 'string' ? v.split(/\s*;\s*/).filter(Boolean) : arr(v));

function mergeLot(a, b) {
  const out = { ...a };
  for (const [k, v] of Object.entries(b)) {
    if (k === 'articles' || k === 'points_cles') continue;
    if (blank(out[k]) && !blank(v)) out[k] = v;
  }
  out.points_cles = [...new Set([...splitList(a.points_cles), ...splitList(b.points_cles)])];
  const arts = new Map();
  for (const ar of [...arr(a.articles), ...arr(b.articles)]) {
    const key = `${ar.numero_prix || ''}|${String(ar.designation || '').toLowerCase()}`;
    arts.set(key, arts.has(key) ? mergeLot(arts.get(key), ar) : { ...ar });
  }
  out.articles = [...arts.values()];
  return out;
}

export function assemble({ analyste, lotsBatches, bpuBatches, router, runId }) {
  const an = agentValue(analyste);
  const a = an.ok ? { ...an.value } : { warnings: [`Réponse de l'Analyste illisible ou en erreur : ${an.error}`] };
  a.warnings = [...arr(a.warnings), ...arr(router.warnings)];
  if (an.repaired) a.warnings.push("Réponse de l'Analyste réparée (JSON mal fermé) : vérifier la fin de l'analyse.");

  const lotMap = new Map();
  for (const item of arr(lotsBatches)) {
    const r = agentValue(item.json);
    if (!r.ok) {
      a.warnings.push(`Lots ${arr(item.lots).join(', ') || `partie ${item.batch}`} : extraction échouée (${r.error})`);
      continue;
    }
    for (const l of arr(r.value.lots)) {
      if (!l || blank(l.numero_lot)) continue;
      for (const ar of arr(l.articles)) for (const f of ['exigences_cles', 'points_cles']) if (typeof ar[f] === 'string') ar[f] = splitList(ar[f]);
      const key = String(l.numero_lot).trim();
      lotMap.set(key, lotMap.has(key) ? mergeLot(lotMap.get(key), l) : mergeLot({}, l));
    }
    a.warnings.push(...arr(r.value.non_extraits));
  }
  const lots = [...lotMap.values()].sort((x, y) => (Number(x.numero_lot) || 0) - (Number(y.numero_lot) || 0));
  if (!lots.length) a.warnings.push('Aucun lot extrait.');

  const bpuMap = new Map();
  const etats = new Set();
  for (const item of arr(bpuBatches)) {
    const r = agentValue(item.json);
    if (!r.ok) {
      a.warnings.push(`BPU partie ${item.batch} : extraction échouée (${r.error})`);
      continue;
    }
    if (r.value.bordereau_etat) etats.add(r.value.bordereau_etat);
    for (const l of arr(r.value.lignes)) {
      if (!l || (!l.designation && !l.numero)) continue;
      bpuMap.set([l.lot, l.groupe, l.numero, l.designation].join('|'), {
        lot: l.lot ?? '', groupe: l.groupe ?? '', numero: l.numero ?? '', parent: l.parent ?? '',
        designation: l.designation ?? '', unite: l.unite ?? '', quantite: l.quantite ?? '',
        prix_unitaire: l.prix_unitaire ?? '', prix_total: l.prix_total ?? '', source: l.source ?? '',
      });
    }
    a.warnings.push(...arr(r.value.non_extraits));
  }
  const bpu = [...bpuMap.values()].sort((x, y) => (Number(x.lot) || 0) - (Number(y.lot) || 0) || (Number(x.numero) || 0) - (Number(y.numero) || 0));
  if (blank(a.lots_resume)) a.lots_resume = `${lots.length} lots extraits.`;
  if (blank(a.bpu_resume)) a.bpu_resume = `Bordereau : ${bpu.length} lignes extraites${etats.size ? ` (état : ${[...etats].join(', ')})` : ''}.`;

  const usage = {
    analyste: (analyste || {}).usage || null,
    lots: arr(lotsBatches).map((i) => (i.json || {}).usage || null),
    bpu: arr(bpuBatches).map((i) => (i.json || {}).usage || null),
  };
  const result = { schema_version: '1.0', generated_at: new Date().toISOString(), run_id: runId, files: router.files, ...a, lots, bpu, usage };

  // ---------- HTML (v1 page) ----------
  const txt = (v) => (v === undefined || v === null ? '' : typeof v !== 'object' ? String(v) : Array.isArray(v) ? v.map(txt).join(' ; ') : Object.values(v).map(txt).filter(Boolean).join(' · '));
  const e = (v) => txt(v).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const ev = (x) => { x = x || {}; if (!x.excerpt && !x.source_filename) return ''; return `<div class="ev">« ${e(x.excerpt)} » <span>${e(x.source_filename)}${x.page_number ? ' p.' + e(x.page_number) : ''}</span></div>`; };
  const table = (rows, cols) => rows.length ? `<table><tr>${cols.map((c) => `<th>${e(c[0])}</th>`).join('')}</tr>${rows.map((r) => `<tr>${cols.map((c) => `<td>${typeof c[1] === 'function' ? c[1](r) : e(r[c[1]])}</td>`).join('')}</tr>`).join('')}</table>` : '<p class="vide">Rien dans le dossier.</p>';
  const id = a.ao_identity || {};
  const sev = { critique: 4, eleve: 3, modere: 2, faible: 1 };
  const risks = arr(a.risks).slice().sort((x, y) => (sev[y.gravite] || 0) - (sev[x.gravite] || 0) || (y.probabilite * y.impact || 0) - (x.probabilite * x.impact || 0));
  const riskCard = (r) => `<div class="risk g-${e(r.gravite)}"><b>${e(r.libelle)}</b> <span class="tag">${e(r.gravite)} · ${e(r.categorie)} · P${e(r.probabilite)}×I${e(r.impact)}</span><p>${e(r.justification)}</p>${r.mitigation ? `<p><i>Parade :</i> ${e(r.mitigation)}</p>` : ''}${ev(r.evidence)}</div>`;
  const fmtDate = (c) => [c.date, c.heure].filter(Boolean).join(' ') || (c.delai_jours ? `${c.delai_jours} j ${c.sens || ''} ${c.par_rapport_a || ''}` : '');
  const docs = a.required_documents || {};
  const dossiers = [['dossier_administratif', 'Dossier administratif'], ['dossier_technique', 'Dossier technique'], ['dossier_additif', 'Dossier additif'], ['offre_financiere', 'Offre financière']];
  const kv = (rows) => table(arr(rows), [['Point', 'libelle'], ['Valeur', 'valeur'], ['Source', (r) => ev(r.evidence)]]);
  const evl = a.evaluation || {};
  // The agent points to the spec pages ('fichier p.A-B'); the original text is shown from the Router's pages.
  const allPages = arr(router.pagesRows);
  const specPages = (ref) => {
    const m = String(ref || '').match(/^(.*?)\s*p\.?\s*(\d+)(?:\s*[-–à]+\s*(\d+))?/i);
    if (!m) return '';
    const f = m[1].replace(/[,;:\s]+$/, '').trim(), from = +m[2], to = +(m[3] || m[2]);
    const ps = allPages.filter((p) => p.fileName === f && p.page >= from && p.page <= to);
    return ps.length ? `<details><summary>Descriptif technique (${e(ref)})</summary><pre class="spec">${e(ps.map((p) => p.text).join('\n\n'))}</pre></details>` : `<p class="vide">Descriptif : ${e(ref)}</p>`;
  };
  const bpuByLot = bpu.reduce((m, l) => ((m[l.lot || '1'] = m[l.lot || '1'] || []).push(l), m), {});
  const sections = [
    ['synthese', 'Synthèse', `<dl>${[['Référence', id.ao_reference], ['Objet', id.objet], ['Maître d\'ouvrage', id.organisme], ['Nature', id.ao_nature], ['Procédure', id.ao_type_procedure], ['Mode d\'attribution', id.mode_attribution], ['Jugement', id.mode_jugement], ['Remise / ouverture des plis', id.date_soumission], ['Estimation', (id.estimation || {}).raw], ['Caution provisoire', (id.caution_provisoire || {}).raw], ['Validité des offres', id.validite_offres], ['Lieu', id.lieu_livraison], ['Délai', id.delai_livraison], ['Garantie', id.garantie], ['Allotissement', a.allotissement]].filter((x) => x[1]).map((x) => `<dt>${e(x[0])}</dt><dd>${e(x[1])}</dd>`).join('')}</dl><p class="resume">${e(a.summary_paragraph).replace(/\*([^*]+)\*/g, '<mark>$1</mark>')}</p>`],
    ['risques', `Risques (${risks.length})`, risks.length ? risks.slice(0, 5).map(riskCard).join('') + (risks.length > 5 ? `<details><summary>Autres risques (${risks.length - 5})</summary>${risks.slice(5).map(riskCard).join('')}</details>` : '') : '<p class="vide">Aucun risque fondé sur le dossier.</p>'],
    ['calendrier', 'Calendrier', table(arr(a.chronologie), [['Événement', 'evenement'], ['Date', (c) => e(fmtDate(c)) + (c.calculee === 'oui' ? ' <span class="tag">calculée</span>' : '')], ['Source', (c) => ev(c.evidence)]])],
    ['taches', 'Tâches', table(arr(a.todo_list), [['Composant', 'composant'], ['Tâche', (r) => e(r.tache || r.action || r.content || r.libelle)], ['Échéance', 'echeance'], ['Notes', 'notes']])],
    ['pieces', 'Pièces à fournir', dossiers.map(([k, t]) => `<h3>${t}</h3>` + table(arr(docs[k]), [['Pièce', 'item'], ['Étape', 'etape'], ['Condition', 'condition'], ['Requis', 'requis'], ['Notes', 'notes']])).join('') + (arr(docs.moyen_envoi).length ? `<h3>Moyens d'envoi</h3><ul>${arr(docs.moyen_envoi).map((m) => `<li>${e(m)}</li>`).join('')}</ul>` : '')],
    ['personnel', 'Personnel', table(arr(a.personnel_cle), [['Profil', 'profil'], ['Exigence', 'exigence'], ['Nombre', 'nombre'], ['Qualification', 'qualification'], ['Expérience (ans)', 'experience_min_annees'], ['Source', (r) => ev(r.evidence)]])],
    ['evaluation', 'Évaluation', table(arr(a.evaluation_criteria), [['Critère', 'critere'], ['Note max', 'note_max'], ['Lot', 'lot'], ['Source', (r) => ev(r.evidence)]]) + `<dl>${[['Poids technique', evl.poids_technique], ['Poids financier', evl.poids_financier], ['Seuil technique', evl.seuil_technique], ['Formule note financière', evl.formule_note_financiere], ['Formule note finale', evl.formule_note_finale], ['Offres anormales', evl.offres_anormales]].filter((x) => x[1]).map((x) => `<dt>${e(x[0])}</dt><dd>${e(x[1])}</dd>`).join('')}</dl>${ev(evl.evidence)}`],
    ['garanties', 'Garanties et pénalités', '<h3>Garanties</h3>' + table(arr(a.guarantees), [['Type', 'type'], ['Libellé', 'libelle'], ['Montant (DH)', 'montant_dhs'], ['Taux %', 'taux_pct'], ['Constitution', 'moment_constitution'], ['Libération', 'moment_liberation'], ['Source', (r) => ev(r.evidence)]]) + '<h3>Pénalités</h3>' + table(arr(a.penalties), [['Pénalité', 'libelle'], ['Lot', 'lot'], ['Taux', 'taux'], ['Plafond', 'plafond'], ['Article', 'reference'], ['Source', (r) => ev(r.evidence)]])],
    ['conditions', 'Conditions', '<h3>Paiement</h3>' + kv(a.payment_terms) + '<h3>Procédure</h3>' + kv(a.procedural_rules) + '<h3>Niveaux de service</h3>' + kv(a.service_levels)],
    ['lots', `Lots (${lots.length})`, (a.lots_resume ? `<p>${e(a.lots_resume)}</p>` : '') + (lots.length ? lots.map((l) => `<details><summary>Lot ${e(l.numero_lot)} — ${e(l.titre || l.titre_lot)}</summary><dl>${[['Caution provisoire (DH)', l.caution_provisoire_dhs], ['Estimation (DH)', l.estimation_dhs], ['Délai (jours)', l.delai_execution_jours], ['Lieu', l.lieu_execution], ['Source', l.source]].filter((x) => x[1]).map((x) => `<dt>${e(x[0])}</dt><dd>${e(x[1])}</dd>`).join('')}</dl>${arr(l.points_cles).length ? `<ul>${arr(l.points_cles).map((p) => `<li>${e(p)}</li>`).join('')}</ul>` : ''}${arr(l.articles).map((ar) => `<h4>Prix ${e(ar.numero_prix)} — ${e(ar.designation)} (${e(ar.quantite_totale)} ${e(ar.unite)})</h4>${arr(ar.exigences_cles).length ? `<b>Exigences clés</b><ul>${arr(ar.exigences_cles).map((x) => `<li>${e(x)}</li>`).join('')}</ul>` : ''}${ar.pages_specs ? specPages(ar.pages_specs) : ''}`).join('')}</details>`).join('') : '<p class="vide">Aucun lot extrait.</p>')],
    ['bordereau', `Bordereau des prix (${bpu.length} lignes)`, (a.bpu_resume ? `<p>${e(a.bpu_resume)}</p>` : '') + (bpu.length ? Object.entries(bpuByLot).map(([lot, ls]) => `<details><summary>Lot ${e(lot)} — ${ls.length} lignes</summary>${table(ls, [['N°', 'numero'], ['Groupe', 'groupe'], ['Désignation', 'designation'], ['Unité', 'unite'], ['Qté', 'quantite'], ['PU', 'prix_unitaire'], ['Total', 'prix_total'], ['Source', 'source']])}</details>`).join('') : '<p class="vide">Aucune ligne extraite.</p>')],
    ['documents', 'Documents', arr(a.document_classification).map((d) => `<div class="doc"><b>${e(d.fileName)}</b> <span class="tag">${e(d.type)} · p.${e(d.pages)}</span><div>${e(d.local_label)}</div><p>${e(d.summary_text)}</p>${arr(d.key_findings).length ? `<ul>${arr(d.key_findings).map((x) => `<li>${e(typeof x === 'string' ? x : JSON.stringify(x))}</li>`).join('')}</ul>` : ''}${arr(d.vigilance).length ? `<p><b>Vigilance</b></p><ul>${arr(d.vigilance).map((x) => `<li>${e(x)}</li>`).join('')}</ul>` : ''}${arr(d.informations_manquantes).length ? `<p class="vide">Absent de cette pièce : ${arr(d.informations_manquantes).map(e).join(' ; ')}</p>` : ''}</div>`).join('') || '<p class="vide">—</p>'],
    ['avertissements', `Avertissements (${arr(a.warnings).length})`, arr(a.warnings).length ? `<ul>${arr(a.warnings).map((w) => `<li>${e(w)}</li>`).join('')}</ul>` : '<p class="vide">Aucun.</p>'],
  ];
  const css = `body{font:14px/1.5 system-ui,sans-serif;margin:0;color:#1f2937;background:#f8fafc}nav{position:sticky;top:0;background:#0f172a;padding:8px 12px;display:flex;flex-wrap:wrap;gap:4px 12px;z-index:1}nav a{color:#e2e8f0;text-decoration:none;font-size:13px}main{max-width:1100px;margin:auto;padding:16px}section{background:#fff;border:1px solid #e5e7eb;border-radius:8px;padding:12px 16px;margin:12px 0}h1{font-size:20px}h2{font-size:17px;border-bottom:2px solid #e5e7eb;padding-bottom:4px}h3{font-size:15px;margin:12px 0 4px}table{border-collapse:collapse;width:100%;font-size:13px}th,td{border:1px solid #e5e7eb;padding:4px 6px;text-align:left;vertical-align:top}th{background:#f1f5f9}dl{display:grid;grid-template-columns:220px 1fr;gap:2px 12px}dt{font-weight:600;color:#475569}.ev{font-size:12px;color:#475569;font-style:italic}.ev span{font-style:normal;color:#64748b}.tag{font-size:11px;background:#e2e8f0;border-radius:4px;padding:1px 5px}.risk{border-left:4px solid #94a3b8;padding:4px 10px;margin:8px 0}.g-critique{border-color:#dc2626}.g-eleve{border-color:#ea580c}.g-modere{border-color:#ca8a04}.g-faible{border-color:#16a34a}.vide{color:#94a3b8}mark{background:#fef08a}summary{cursor:pointer;font-weight:600;margin:6px 0}.doc{border-bottom:1px solid #f1f5f9;padding:6px 0}.spec{white-space:pre-wrap;font:12px/1.45 ui-monospace,monospace;background:#f8fafc;border:1px solid #e5e7eb;padding:8px;max-height:480px;overflow:auto}`;
  const html = `<!doctype html><html lang="fr"><head><meta charset="utf-8"><title>Analyse AO ${e(id.ao_reference)}</title><style>${css}</style></head><body><nav>${sections.map(([k, t]) => `<a href="#${k}">${e(t)}</a>`).join('')}</nav><main><h1>${e(id.ao_reference)} — ${e(id.objet)}</h1>${sections.map(([k, t, body]) => `<section id="${k}"><h2>${e(t)}</h2>${body}</section>`).join('')}<p class="vide">Run ${e(runId)} · ${e(result.generated_at)}</p></main></body></html>`;

  return {
    runId,
    html,
    result_json: JSON.stringify(result),
    files: JSON.stringify(result.files),
    lotsRows: lots.map((l) => ({ runId, numero_lot: String(l.numero_lot), titre: String(l.titre || l.titre_lot || ''), lot_json: JSON.stringify(l) })),
    bpuRows: bpu.map((l) => ({ runId, lot: String(l.lot), groupe: String(l.groupe), numero: String(l.numero), parent: String(l.parent), designation: String(l.designation), unite: String(l.unite), quantite: String(l.quantite), prix_unitaire: String(l.prix_unitaire), prix_total: String(l.prix_total), source: String(l.source) })),
  };
}
