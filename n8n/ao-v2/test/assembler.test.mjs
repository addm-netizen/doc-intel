import assert from 'node:assert/strict';
import fs from 'node:fs';
import { test } from 'node:test';

import { assemble } from '../assembler.js';

const V1_KEYS = ['schema_version', 'generated_at', 'run_id', 'files', 'lots', 'bpu', 'usage'];
const ANALYSTE_KEYS = Object.keys(JSON.parse(fs.readFileSync(new URL('../schemas/analyste.json', import.meta.url))).properties);

const analysteOut = (extra = {}) => ({
  structuredOutput: {
    ao_identity: { ao_reference: 'AO 12/2026', objet: 'Matériel médical' },
    summary_paragraph: 'Résumé *important*.',
    risks: [{ libelle: 'Délai court', gravite: 'eleve', categorie: 'delai', probabilite: '3', impact: '4' }],
    chronologie: [], todo_list: [], required_documents: {}, document_classification: [],
    lots_resume: '', bpu_resume: '', warnings: ['Avertissement analyste'],
    ...extra,
  },
  usage: { inputTokens: 1000, outputTokens: 200 },
});
const ok = (batch, structuredOutput) => ({ batch, json: { structuredOutput, usage: { inputTokens: 10 } } });
const lot = (n, articles, extra = {}) => ({ numero_lot: String(n), titre: `Lot ${n}`, articles, ...extra });
const art = (num, designation, extra = {}) => ({ numero_prix: String(num), designation, unite: 'U', quantite_totale: '1', ...extra });
const line = (lot, numero, designation) => ({ lot: String(lot), groupe: '', numero: String(numero), parent: '', designation, unite: 'U', quantite: '1', prix_unitaire: '', prix_total: '', source: 'BPDE.pdf p.1' });

const router = {
  files: [{ fileName: 'CPS.pdf', pages: 3, kind: 'pdf', status: 'parsed' }],
  warnings: ['notes.txt : non lu (unsupported_type)'],
  pagesRows: [{ runId: 'run1', fileName: 'CPS.pdf', page: 2, section: 'CPS', text: 'Spécifications du lot 1' }],
};

const base = () => ({
  analyste: analysteOut(),
  lotsBatches: [ok(1, { lots: [lot(1, [art(1, 'TABLE')]), lot(2, [art(1, 'SCIALYTIQUE')])], non_extraits: [] })],
  bpuBatches: [ok(1, { lignes: [line(1, 1, 'TABLE'), line(2, 1, 'SCIALYTIQUE')], bordereau_etat: 'vierge', non_extraits: [] })],
  router,
  runId: 'run1',
});

test('same contract keys as v1', () => {
  const out = assemble(base());
  const r = JSON.parse(out.result_json);
  for (const k of [...V1_KEYS, ...ANALYSTE_KEYS.filter((k) => ['ao_identity', 'summary_paragraph', 'risks', 'warnings', 'lots_resume', 'bpu_resume'].includes(k))])
    assert.ok(k in r, k);
  assert.equal(r.schema_version, '1.0');
  assert.equal(r.run_id, 'run1');
  assert.deepEqual(r.files, router.files);
});

test('lots merged across batches', () => {
  const input = base();
  input.lotsBatches = [
    ok(1, { lots: [lot(2, [art(1, 'SCIALYTIQUE')], { caution_provisoire_dhs: '', points_cles: ['a'] }), lot(1, [art(1, 'TABLE')])], non_extraits: [] }),
    ok(2, { lots: [lot(2, [art(1, 'SCIALYTIQUE'), art(2, 'ASPIRATEUR')], { caution_provisoire_dhs: '8000', points_cles: ['a', 'b'] })], non_extraits: [] }),
  ];
  const r = JSON.parse(assemble(input).result_json);
  assert.deepEqual(r.lots.map((l) => l.numero_lot), ['1', '2']);
  const l2 = r.lots[1];
  assert.equal(l2.caution_provisoire_dhs, '8000');
  assert.deepEqual(l2.articles.map((a) => a.designation), ['SCIALYTIQUE', 'ASPIRATEUR']);
  assert.deepEqual(l2.points_cles, ['a', 'b']);
});

test('bpu deduped on key', () => {
  const input = base();
  input.bpuBatches = [
    ok(1, { lignes: [line(2, 1, 'B'), line(1, 2, 'A2'), line(1, 1, 'A1')], bordereau_etat: 'vierge', non_extraits: [] }),
    ok(2, { lignes: [line(1, 1, 'A1'), line(10, 1, 'J')], bordereau_etat: 'vierge', non_extraits: [] }),
  ];
  const r = JSON.parse(assemble(input).result_json);
  assert.deepEqual(r.bpu.map((l) => `${l.lot}-${l.numero}`), ['1-1', '1-2', '2-1', '10-1']);
});

test('failed batch becomes warning', () => {
  const input = base();
  input.bpuBatches.push({ batch: 2, json: { error: 'invalid JSON' } });
  input.lotsBatches.push({ batch: 2, lots: ['4'], json: { error: { message: 'timeout' } } });
  const out = assemble(input);
  const r = JSON.parse(out.result_json);
  assert.equal(r.bpu.length, 2, 'the good batch is kept');
  assert.ok(r.warnings.some((w) => w.includes('BPU') && w.includes('partie 2') && w.includes('invalid JSON')));
  assert.ok(r.warnings.some((w) => w.includes('Lots') && w.includes('4') && w.includes('timeout')));
  assert.ok(out.html.includes('<html'));
});

test('text answers are parsed when there is no structured output', () => {
  const input = base();
  input.bpuBatches = [{ batch: 1, json: { text: 'Voici :\n```json\n{"lignes":[{"lot":"1","numero":"9","designation":"X"}],"bordereau_etat":"vierge","non_extraits":[]}\n```' } }];
  const r = JSON.parse(assemble(input).result_json);
  assert.deepEqual(r.bpu.map((l) => l.numero), ['9']);
});

test('non extraits and router warnings carried', () => {
  const input = base();
  input.lotsBatches[0].json.structuredOutput.non_extraits = ['Lot 3 : descriptif absent'];
  const r = JSON.parse(assemble(input).result_json);
  for (const w of ['Avertissement analyste', 'notes.txt : non lu (unsupported_type)', 'Lot 3 : descriptif absent'])
    assert.ok(r.warnings.includes(w), w);
});

test('resumes filled when empty', () => {
  const r = JSON.parse(assemble(base()).result_json);
  assert.match(r.lots_resume, /2 lots/);
  assert.match(r.bpu_resume, /2 lignes/);
  assert.match(r.bpu_resume, /vierge/);
  const kept = assemble({ ...base(), analyste: analysteOut({ lots_resume: 'Deux lots.' }) });
  assert.equal(JSON.parse(kept.result_json).lots_resume, 'Deux lots.');
});

test('html renders lots and bpu', () => {
  const input = base();
  input.lotsBatches[0].json.structuredOutput.lots[0].articles[0].pages_specs = 'CPS.pdf p.2';
  const { html } = assemble(input);
  for (const s of ['Lot 1', 'Lot 2', 'SCIALYTIQUE', 'Spécifications du lot 1', 'AO 12/2026', '<mark>important</mark>'])
    assert.ok(html.includes(s), s);
  assert.ok(!html.includes('undefined'));
});

test('rows for tables', () => {
  const out = assemble(base());
  assert.equal(out.lotsRows.length, 2);
  assert.deepEqual(JSON.parse(out.lotsRows[0].lot_json).numero_lot, '1');
  assert.deepEqual(Object.keys(out.lotsRows[0]), ['runId', 'numero_lot', 'titre', 'lot_json']);
  assert.deepEqual(Object.keys(out.bpuRows[0]), ['runId', 'lot', 'groupe', 'numero', 'parent', 'designation', 'unite', 'quantite', 'prix_unitaire', 'prix_total', 'source']);
  assert.equal(out.files, JSON.stringify(router.files));
});

test('analyste text with a wrong closer is repaired', () => {
  // seen on run 686: the warnings array closed with } instead of ]}
  const input = base();
  input.analyste = { text: '{"ao_identity":{"ao_reference":"AO 12/2026"},"risks":[],"warnings":["a","b"}' };
  const r = JSON.parse(assemble(input).result_json);
  assert.equal(r.ao_identity.ao_reference, 'AO 12/2026');
  assert.ok(r.warnings.includes('a') && r.warnings.includes('b'));
  assert.ok(r.warnings.some((w) => w.includes('réparée')));
});

test('truncated analyste text is closed', () => {
  const input = base();
  input.analyste = { text: '```json\n{"ao_identity":{"ao_reference":"AO 9"},"warnings":["coupé", "fin du te' };
  const r = JSON.parse(assemble(input).result_json);
  assert.equal(r.ao_identity.ao_reference, 'AO 9');
  assert.ok(r.warnings.includes('coupé'));
});

test('valid text answer is not flagged as repaired', () => {
  const input = base();
  input.analyste = { text: 'Voici :\n```json\n{"ao_identity":{"ao_reference":"AO 1"},"warnings":[]}\n```' };
  const r = JSON.parse(assemble(input).result_json);
  assert.equal(r.ao_identity.ao_reference, 'AO 1');
  assert.ok(!r.warnings.some((w) => w.includes('réparée')));
});
