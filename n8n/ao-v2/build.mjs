// Builds n8n/ao-v2/dist/workflow.js (n8n Workflow SDK code) for "AO · Analyse v2".
// The Router and Assembler logic (router.js, assembler.js — unit-tested with node --test)
// is inlined into Code nodes; schemas come from schemas/*.json.
// Run: node n8n/ao-v2/build.mjs

import fs from 'node:fs';

const here = (p) => new URL(p, import.meta.url);
const read = (p) => fs.readFileSync(here(p), 'utf8');
const stripExports = (src) => src.replace(/^export (const|function) /gm, '$1 ');

const DOC_INTEL = 'https://marouanecarmed--doc-intel-web.us-east.modal.run';
const AGENTS = { analyste: 'mJKsQYpsk6Rbw5IH', lots: '2rJGbYXAwyzapxdC', bpu: '5evdb9vA1FKHD5C9' };
const TABLES = { pages: '02KNaQSapEeV0FTt', lots: 'k2C9uOXUIUtjTR0j', bpu: 'Zb2dy5vYShcNqTGs', results: 'DrTHcu0A4QJ4wl2Y' };
const DOC_INTEL_CRED = { id: 'x2aBmpF8bzE0UtfS', name: 'doc-intel API' };
const POLL_MAX_RUNS = 240; // 240 × 5 s = 20 min

const routerCode = `${stripExports(read('./router.js'))}
return [{ json: route($input.first().json, $execution.id, DEFAULTS) }];
`;

const assemblerCode = `${stripExports(read('./assembler.js'))}
const router = $('Router').first().json;
const wrap = (name, batches) => {
  let items = [];
  try { items = $(name).all(); } catch (err) { items = []; }
  return items.map((it, i) => ({ batch: (batches[i] || {}).batch ?? i + 1, lots: (batches[i] || {}).lots, json: it.json }));
};
const out = assemble({
  analyste: $('Analyste').first().json,
  lotsBatches: wrap('Lots', router.lots),
  bpuBatches: $('BPU').isExecuted ? wrap('BPU', router.bpu) : [],
  router,
  runId: router.runId,
});
return [{ json: { ...out, status: 'ok', error: '' } }];
`;

const errorCode = `const j = $json || {};
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
let stage = 'doc-intel';
let reason;
if (j.status === 'failed') reason = (j.error && (j.error.code + ' — ' + j.error.message)) || 'échec';
else if (j.error) { stage = 'doc-intel (envoi du dossier)'; reason = typeof j.error === 'string' ? j.error : (j.error.message || JSON.stringify(j.error)); }
else reason = "délai d'attente dépassé (20 min)";
const message = stage + ' : ' + reason;
const html = '<!doctype html><html lang="fr"><head><meta charset="utf-8"><title>Analyse impossible</title></head>'
  + '<body style="font:15px/1.5 system-ui,sans-serif;max-width:760px;margin:40px auto;padding:0 16px">'
  + '<h1>Analyse impossible</h1><p><b>Étape :</b> ' + esc(stage) + '</p><p><b>Raison :</b> ' + esc(reason) + '</p>'
  + '<p>Run ' + esc($execution.id) + '</p></body></html>';
return [{ json: { runId: $execution.id, files: '[]', status: 'error', result_json: '', error: message, html } }];
`;

const rowsCode = (field) => `return $('Assembler').first().json.${field}.map((r) => ({ json: r }));\n`;
const listCode = (field) => `return $('Router').first().json.${field}.map((r) => ({ json: r }));\n`;

const schema = (name) => JSON.stringify(JSON.parse(read(`./schemas/${name}.json`)));

// schemaName = null: plain text answer, parsed (and repaired if needed) by the Assembler.
// All three agents answer in text: the Analyste's ~10k-token structured answer came back
// with one bracket wrong and n8n dropped it (run 686, DeepSeek), and Gemini refuses the
// Lots/BPU schemas outright ("too many states for serving", run 688).
const agentParams = (agent, message, sessionSuffix, schemaName, invokeMode) => ({
  agentId: { __rl: true, mode: 'id', value: AGENTS[agent] },
  message,
  ...(schemaName
    ? { useStructuredOutput: true, schemaType: 'manual', outputSchema: schema(schemaName) }
    : { useStructuredOutput: false }),
  advanced: {
    enableStreaming: false,
    invokeMode,
    session: { session: { sessionIdType: 'customKey', sessionKey: `={{ $execution.id }}-${sessionSuffix}` } },
  },
});

const S = JSON.stringify;
const ifString = (left) => ({
  conditions: {
    options: { caseSensitive: true, leftValue: '', typeValidation: 'loose' },
    conditions: [{ leftValue: left, operator: { type: 'string', operation: 'notEmpty', singleValue: true } }],
    combinator: 'and',
  },
  options: {},
});
const rule = (key, left, operator, right) => ({
  renameOutput: true,
  outputKey: key,
  conditions: {
    options: { caseSensitive: true, leftValue: '', typeValidation: 'loose' },
    conditions: [{ leftValue: left, operator, rightValue: right }],
    combinator: 'and',
  },
});
const resultColumns = ['runId', 'files', 'status', 'result_json', 'error'];

const code = `import { workflow, node, trigger, ifElse, switchCase, expr } from '@n8n/workflow-sdk';

const depot = trigger({
  type: 'n8n-nodes-base.formTrigger',
  version: 2.7,
  config: {
    name: 'Dépôt du dossier',
    parameters: ${S({
      formTitle: 'AO · Analyse v2',
      formDescription: "Déposez le dossier d'appel d'offres : un ZIP (même imbriqué) ou les fichiers (PDF, Excel, Word, images). L'analyse s'affiche à la fin.",
      formFields: { values: [{ fieldLabel: 'Dossier', fieldType: 'file', fieldName: 'dossier', requiredField: true, multipleFiles: true }] },
      options: { appendAttribution: false, buttonLabel: "Lancer l'analyse", path: 'ao-analyse' },
    })}
  },
  output: [{ submittedAt: '2026-11-30T12:00:00.000Z' }]
});

const zipper = node({
  type: 'n8n-nodes-base.compression',
  version: 1.2,
  config: {
    name: 'Regrouper en ZIP',
    parameters: { operation: 'compress', binaryPropertyName: expr('{{ Object.keys($binary).join(",") }}'), outputFormat: 'zip', fileName: 'dossier.zip', binaryPropertyOutput: 'file' }
  },
  output: [{}]
});

const createJob = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.5,
  config: {
    name: 'doc-intel · job',
    onError: 'continueRegularOutput',
    parameters: {
      method: 'POST',
      url: ${S(`${DOC_INTEL}/v1/jobs`)},
      authentication: 'genericCredentialType',
      genericAuthType: 'httpBearerAuth',
      sendBody: true,
      contentType: 'multipart-form-data',
      bodyParameters: { parameters: [
        { parameterType: 'formBinaryData', name: 'file', inputDataFieldName: 'file' },
        { name: 'webhook_url', value: ${S(`${DOC_INTEL}/healthz`)} },
        { name: 'metadata', value: expr('{"source":"n8n","run":"{{ $execution.id }}"}') }
      ] },
      options: { timeout: 300000 }
    },
    credentials: { httpBearerAuth: ${S(DOC_INTEL_CRED)} }
  },
  output: [{ job_id: 'job_01EXAMPLE', status: 'queued', created_at: '2026-11-30T12:00:00Z' }]
});

const jobCreated = ifElse({
  version: 2.2,
  config: { name: 'Job créé ?', parameters: ${S(ifString('={{ $json.job_id }}'))} }
});

const jobStatus = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.5,
  config: {
    name: 'doc-intel · statut',
    onError: 'continueRegularOutput',
    parameters: {
      method: 'GET',
      url: expr(${S(`${DOC_INTEL}/v1/jobs/{{ $('doc-intel · job').first().json.job_id }}`)}),
      authentication: 'genericCredentialType',
      genericAuthType: 'httpBearerAuth',
      options: { timeout: 60000 }
    },
    credentials: { httpBearerAuth: ${S(DOC_INTEL_CRED)} }
  },
  output: [{ job_id: 'job_01EXAMPLE', status: 'processing', error: null }]
});

const jobState = switchCase({
  version: 3.2,
  config: {
    name: 'État du job',
    parameters: {
      rules: { values: ${S([
        rule('réussi', '={{ $json.status }}', { type: 'string', operation: 'equals' }, 'succeeded'),
        rule('échoué', '={{ $json.status }}', { type: 'string', operation: 'equals' }, 'failed'),
        rule('trop long', '={{ $runIndex }}', { type: 'number', operation: 'gte' }, POLL_MAX_RUNS),
      ])} },
      options: { fallbackOutput: 'extra', renameFallbackOutput: 'en cours' }
    }
  }
});

const pause = node({
  type: 'n8n-nodes-base.wait',
  version: 1.2,
  config: { name: 'Pause 5 s', parameters: { resume: 'timeInterval', amount: 5, unit: 'seconds' } },
  output: [{}]
});

const getResult = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.5,
  config: {
    name: 'doc-intel · résultat',
    parameters: {
      method: 'GET',
      url: expr(${S(`${DOC_INTEL}/v1/jobs/{{ $json.job_id }}/result`)}),
      authentication: 'genericCredentialType',
      genericAuthType: 'httpBearerAuth',
      options: { timeout: 120000 }
    },
    credentials: { httpBearerAuth: ${S(DOC_INTEL_CRED)} }
  },
  output: [{ job_id: 'job_01EXAMPLE', schema: '2', files: [], chunks: [] }]
});

const routerNode = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Router', parameters: { mode: 'runOnceForAllItems', jsCode: ${S(routerCode)} } },
  output: [{ runId: '1', files: [], pagesRows: [], analyste: { message: '' }, lots: [], bpu: [], warnings: [] }]
});

const pagesList = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Pages', parameters: { mode: 'runOnceForAllItems', jsCode: ${S(listCode('pagesRows'))} } },
  output: [{ runId: '1', fileName: 'CPS.pdf', page: 1, section: 'CPS', text: '' }]
});

const savePages = node({
  type: 'n8n-nodes-base.dataTable',
  version: 1.1,
  config: {
    name: 'Enregistrer les pages',
    onError: 'continueRegularOutput',
    alwaysOutputData: true,
    parameters: { resource: 'row', operation: 'insert', dataTableId: { __rl: true, mode: 'id', value: ${S(TABLES.pages)}, cachedResultName: 'AO Pages' }, columns: { mappingMode: 'autoMapInputData', value: {} }, options: { optimizeBulk: true } }
  },
  output: [{}]
});

const analyste = node({
  type: 'n8n-nodes-base.messageAnAgent',
  version: 3.1,
  config: {
    name: 'Analyste',
    executeOnce: true,
    onError: 'continueRegularOutput',
    parameters: ${S(agentParams('analyste', "={{ $('Router').first().json.analyste.message }}", 'analyste', null, 'allItems'))}
  },
  output: [{ text: '', structuredOutput: {}, usage: null }]
});

const lotsList = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Lots à extraire', parameters: { mode: 'runOnceForAllItems', jsCode: ${S(listCode('lots'))} } },
  output: [{ batch: 1, lots: ['1'], message: '' }]
});

const lotsAgent = node({
  type: 'n8n-nodes-base.messageAnAgent',
  version: 3.1,
  config: {
    name: 'Lots',
    onError: 'continueRegularOutput',
    parameters: ${S(agentParams('lots', '={{ $json.message }}', 'lots-{{ $json.batch }}', null, 'perItem'))}
  },
  output: [{ text: '', structuredOutput: { lots: [], non_extraits: [] }, usage: null }]
});

const hasBpu = ifElse({
  version: 2.2,
  config: {
    name: 'Bordereau à extraire ?',
    executeOnce: true,
    parameters: {
      conditions: {
        options: { caseSensitive: true, leftValue: '', typeValidation: 'loose' },
        conditions: [{ leftValue: expr("{{ $('Router').first().json.bpu.length }}"), operator: { type: 'number', operation: 'gt' }, rightValue: 0 }],
        combinator: 'and'
      },
      options: {}
    }
  }
});

const bpuList = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Parties du bordereau', parameters: { mode: 'runOnceForAllItems', jsCode: ${S(listCode('bpu'))} } },
  output: [{ batch: 1, pages: [], message: '' }]
});

const bpuAgent = node({
  type: 'n8n-nodes-base.messageAnAgent',
  version: 3.1,
  config: {
    name: 'BPU',
    onError: 'continueRegularOutput',
    parameters: ${S(agentParams('bpu', '={{ $json.message }}', 'bpu-{{ $json.batch }}', null, 'perItem'))}
  },
  output: [{ text: '', structuredOutput: { lignes: [], bordereau_etat: 'vierge', non_extraits: [] }, usage: null }]
});

const assembler = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Assembler', executeOnce: true, parameters: { mode: 'runOnceForAllItems', jsCode: ${S(assemblerCode)} } },
  output: [{ runId: '1', html: '', result_json: '{}', files: '[]', lotsRows: [], bpuRows: [], status: 'ok', error: '' }]
});

const lotsRows = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Lignes AO Lots', parameters: { mode: 'runOnceForAllItems', jsCode: ${S(rowsCode('lotsRows'))} } },
  output: [{ runId: '1', numero_lot: '1', titre: '', lot_json: '{}' }]
});

const saveLots = node({
  type: 'n8n-nodes-base.dataTable',
  version: 1.1,
  config: {
    name: 'Enregistrer les lots',
    parameters: { resource: 'row', operation: 'insert', dataTableId: { __rl: true, mode: 'id', value: ${S(TABLES.lots)}, cachedResultName: 'AO Lots' }, columns: { mappingMode: 'autoMapInputData', value: {} }, options: { optimizeBulk: true } }
  },
  output: [{}]
});

const bpuRows = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Lignes AO BPU', parameters: { mode: 'runOnceForAllItems', jsCode: ${S(rowsCode('bpuRows'))} } },
  output: [{ runId: '1', lot: '1', groupe: '', numero: '1', parent: '', designation: '', unite: '', quantite: '', prix_unitaire: '', prix_total: '', source: '' }]
});

const saveBpu = node({
  type: 'n8n-nodes-base.dataTable',
  version: 1.1,
  config: {
    name: 'Enregistrer le BPU',
    parameters: { resource: 'row', operation: 'insert', dataTableId: { __rl: true, mode: 'id', value: ${S(TABLES.bpu)}, cachedResultName: 'AO BPU Lines' }, columns: { mappingMode: 'autoMapInputData', value: {} }, options: { optimizeBulk: true } }
  },
  output: [{}]
});

const failure = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Erreur', executeOnce: true, parameters: { mode: 'runOnceForAllItems', jsCode: ${S(errorCode)} } },
  output: [{ runId: '1', files: '[]', status: 'error', result_json: '', error: '', html: '' }]
});

const saveResult = node({
  type: 'n8n-nodes-base.dataTable',
  version: 1.1,
  config: {
    name: 'Enregistrer le résultat',
    executeOnce: true,
    parameters: {
      resource: 'row',
      operation: 'insert',
      dataTableId: { __rl: true, mode: 'id', value: ${S(TABLES.results)}, cachedResultName: 'AO Results' },
      columns: {
        mappingMode: 'defineBelow',
        value: ${S(Object.fromEntries(resultColumns.map((c) => [c, `={{ $json.${c} }}`])))},
        schema: ${S(resultColumns.map((c) => ({ id: c, displayName: c, required: false, defaultMatch: false, display: true, type: 'string', canBeUsedToMatch: true })))}
      }
    }
  },
  output: [{}]
});

const resultPage = node({
  type: 'n8n-nodes-base.form',
  version: 2.6,
  config: {
    name: 'Résultat',
    executeOnce: true,
    parameters: { operation: 'completion', respondWith: 'showText', responseText: expr('{{ $json.html }}') }
  },
  output: [{}]
});

export default workflow('ao-analyse-v2', 'AO · Analyse v2')
  .add(depot)
  .to(zipper)
  .to(createJob)
  .to(jobCreated
    .onTrue(jobStatus.to(jobState
      .onCase(0, getResult.to(routerNode)
        .to(pagesList)
        .to(savePages)
        .to(analyste)
        .to(lotsList)
        .to(lotsAgent)
        .to(hasBpu
          .onTrue(bpuList.to(bpuAgent).to(assembler))
          .onFalse(assembler)))
      .onCase(1, failure)
      .onCase(2, failure)
      .onCase(3, pause.to(jobStatus))))
    .onFalse(failure))
  .add(assembler)
  .to(lotsRows)
  .to(saveLots)
  .add(assembler)
  .to(bpuRows)
  .to(saveBpu)
  .add(assembler)
  .to(saveResult)
  .add(assembler)
  .to(resultPage)
  .add(failure)
  .to(saveResult)
  .add(failure)
  .to(resultPage);
`;

fs.mkdirSync(here('./dist/'), { recursive: true });
fs.writeFileSync(here('./dist/workflow.js'), code);
console.log(`wrote dist/workflow.js (${code.length} chars)`);
