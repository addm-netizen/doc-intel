import { workflow, node, trigger, ifElse, switchCase, expr } from '@n8n/workflow-sdk';

const depot = trigger({
  type: 'n8n-nodes-base.formTrigger',
  version: 2.7,
  config: {
    name: 'Dépôt du dossier',
    parameters: {"formTitle":"AO · Analyse v2","formDescription":"Déposez le dossier d'appel d'offres : un ZIP (même imbriqué) ou les fichiers (PDF, Excel, Word, images). L'analyse s'affiche à la fin.","formFields":{"values":[{"fieldLabel":"Dossier","fieldType":"file","fieldName":"dossier","requiredField":true,"multipleFiles":true}]},"options":{"appendAttribution":false,"buttonLabel":"Lancer l'analyse","path":"ao-analyse"}}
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
      url: "https://marouanecarmed--doc-intel-web.us-east.modal.run/v1/jobs",
      authentication: 'genericCredentialType',
      genericAuthType: 'httpBearerAuth',
      sendBody: true,
      contentType: 'multipart-form-data',
      bodyParameters: { parameters: [
        { parameterType: 'formBinaryData', name: 'file', inputDataFieldName: 'file' },
        { name: 'webhook_url', value: "https://marouanecarmed--doc-intel-web.us-east.modal.run/healthz" },
        { name: 'metadata', value: expr('{"source":"n8n","run":"{{ $execution.id }}"}') }
      ] },
      options: { timeout: 300000 }
    },
    credentials: { httpBearerAuth: {"id":"x2aBmpF8bzE0UtfS","name":"doc-intel API"} }
  },
  output: [{ job_id: 'job_01EXAMPLE', status: 'queued', created_at: '2026-11-30T12:00:00Z' }]
});

const jobCreated = ifElse({
  version: 2.2,
  config: { name: 'Job créé ?', parameters: {"conditions":{"options":{"caseSensitive":true,"leftValue":"","typeValidation":"loose"},"conditions":[{"leftValue":"={{ $json.job_id }}","operator":{"type":"string","operation":"notEmpty","singleValue":true}}],"combinator":"and"},"options":{}} }
});

const jobStatus = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.5,
  config: {
    name: 'doc-intel · statut',
    onError: 'continueRegularOutput',
    parameters: {
      method: 'GET',
      url: expr("https://marouanecarmed--doc-intel-web.us-east.modal.run/v1/jobs/{{ $('doc-intel · job').first().json.job_id }}"),
      authentication: 'genericCredentialType',
      genericAuthType: 'httpBearerAuth',
      options: { timeout: 60000 }
    },
    credentials: { httpBearerAuth: {"id":"x2aBmpF8bzE0UtfS","name":"doc-intel API"} }
  },
  output: [{ job_id: 'job_01EXAMPLE', status: 'processing', error: null }]
});

const jobState = switchCase({
  version: 3.2,
  config: {
    name: 'État du job',
    parameters: {
      rules: { values: [{"renameOutput":true,"outputKey":"réussi","conditions":{"options":{"caseSensitive":true,"leftValue":"","typeValidation":"loose"},"conditions":[{"leftValue":"={{ $json.status }}","operator":{"type":"string","operation":"equals"},"rightValue":"succeeded"}],"combinator":"and"}},{"renameOutput":true,"outputKey":"échoué","conditions":{"options":{"caseSensitive":true,"leftValue":"","typeValidation":"loose"},"conditions":[{"leftValue":"={{ $json.status }}","operator":{"type":"string","operation":"equals"},"rightValue":"failed"}],"combinator":"and"}},{"renameOutput":true,"outputKey":"trop long","conditions":{"options":{"caseSensitive":true,"leftValue":"","typeValidation":"loose"},"conditions":[{"leftValue":"={{ $runIndex }}","operator":{"type":"number","operation":"gte"},"rightValue":240}],"combinator":"and"}}] },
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
      url: expr("https://marouanecarmed--doc-intel-web.us-east.modal.run/v1/jobs/{{ $json.job_id }}/result"),
      authentication: 'genericCredentialType',
      genericAuthType: 'httpBearerAuth',
      options: { timeout: 120000 }
    },
    credentials: { httpBearerAuth: {"id":"x2aBmpF8bzE0UtfS","name":"doc-intel API"} }
  },
  output: [{ job_id: 'job_01EXAMPLE', schema: '2', files: [], chunks: [] }]
});

const routerNode = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Router', parameters: { mode: 'runOnceForAllItems', jsCode: "// AO · Analyse v2 — Router (n8n Code node logic, pure: no n8n globals).\n// Input: a doc-intel schema-2 result. Output: AO Pages rows and the messages for the\n// Analyste (one call), Lots (batches of lots) and BPU (batches of price-table pages).\n// build.mjs inlines this file into the Code node; keep it free of imports.\n\nconst DEFAULTS = {\n  ANALYSTE_MAX_TOKENS: 110000,\n  LOTS_PER_CALL: 3,\n  BPU_BATCH_LINES: 120,\n  LOTS_BATCH_TOKENS: 30000,\n};\nconst CHARS_PER_TOKEN = 3.1; // measured on v1 run 512\n\nconst est = (s) => Math.ceil(String(s).length / CHARS_PER_TOKEN);\nconst norm = (s) => String(s || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase();\n\n// Titles are matched only at the start of a heading line (markdown #, bold, or short CAPS line).\nconst TITLES = [\n  ['AVENANT', /^(avenant|rectificatif)\\b/],\n  ['AVIS', /^(avis\\b|إعلان)/],\n  ['RC', /^reglement de (la )?consultation/],\n  ['BPDE', /^(bordereau des prix|bordereau.detail|detail estimatif|bpu\\b|dqe\\b)/],\n  ['AE_DSH', /^(acte d.?\\s*engagement|declaration sur l.?\\s*honneur)/],\n  ['CPS', /^(cahier des (prescriptions|clauses)|c\\.?p\\.?s\\b|cctp\\b|ccap\\b)/],\n];\nconst NAME_HINTS = [\n  ['AVENANT', /\\b(avenant|rectificatif)\\b/],\n  ['AVIS', /\\bavis\\b/],\n  ['RC', /\\brc\\b|reglement/],\n  ['BPDE', /\\b(bpde|bpu|dqe|bordereau|detail)\\b/],\n  ['AE_DSH', /\\b(ae|dsh|dh|acte|declaration)\\b/],\n  ['CPS', /\\b(cps|cctp|ccap|cahier)\\b/],\n];\nconst TECH = /specifications techniques|caracteristiques techniques|prescriptions techniques|descriptif technique|\\bcctp\\b/;\nconst ANNEX = /^annexe\\b/;\nconst LOT = /^lot\\s*(?:n\\s*[°o.]?\\s*)?(\\d+)\\b/;\nconst ARTICLE = /^(\\d{1,2})\\s+(\\d{1,3})\\s+[a-z]/; // \"5 3 POUSSE SERINGUE\": lot 5, article 3\n\nfunction isHeading(raw) {\n  const t = raw.trim();\n  if (t.startsWith('#') || t.startsWith('**')) return true;\n  return t.length <= 90 && /[A-Z]/.test(t) && t === t.toUpperCase();\n}\nconst headingText = (raw) => norm(raw).replace(/^[#*\\s]+/, '').replace(/\\*+$/, '').trim();\n\nfunction headings(text, firstLines = Infinity) {\n  const lines = String(text || '').split('\\n').filter((l) => l.trim());\n  return lines.slice(0, firstLines).filter(isHeading).map(headingText).filter(Boolean);\n}\n\nfunction titleOf(text) {\n  for (const h of headings(text, 4)) for (const [type, re] of TITLES) if (re.test(h)) return type;\n  return null;\n}\n\nfunction nameHint(fileName) {\n  const n = norm(fileName).replace(/\\.[a-z0-9]+$/, '').replace(/[^a-z0-9]+/g, ' ');\n  for (const [type, re] of NAME_HINTS) if (re.test(n)) return type;\n  return null;\n}\n\n// HTML tables (liteparse uses them for merged headers) -> \"a | b\" rows; images and tags dropped.\nfunction clean(text) {\n  return String(text || '')\n    .replace(/!\\[[^\\]]*\\]\\([^)]*\\)/g, '')\n    .replace(/<\\/t[dh]>\\s*/gi, ' | ')\n    .replace(/<tr[^>]*>/gi, '\\n| ')\n    .replace(/<[^>]+>/g, '')\n    .replace(/[ \\t]+/g, ' ')\n    .replace(/ *\\n */g, '\\n')\n    .replace(/\\n{3,}/g, '\\n\\n')\n    .trim();\n}\n\nfunction isPriceTable(text) {\n  const t = String(text || '');\n  if (/<table/i.test(t)) {\n    const n = norm(clean(t));\n    return /prix (unitaire|total)|designation/.test(n) && /quantite|qte|prix/.test(n);\n  }\n  const header = t.split('\\n').find((l) => l.trim().startsWith('|'));\n  if (!header) return false;\n  const h = norm(header);\n  return h.includes('designation') && (h.includes('quantite') || h.includes('prix') || h.includes('qte'));\n}\n\nfunction lotHeadings(text, known) {\n  const out = [];\n  for (const h of headings(text)) {\n    for (const part of h.split(/(?=\\blot\\s*n)/)) {\n      const m = part.trim().match(LOT);\n      if (m) out.push(m[1]);\n    }\n    const a = h.match(ARTICLE);\n    if (a && known.has(a[1])) out.push(a[1]);\n  }\n  return out;\n}\n\nfunction opensWithTable(text) {\n  const first = String(text || '').split('\\n').find((l) => l.trim());\n  return Boolean(first) && /^\\s*(<table|\\|)/i.test(first);\n}\n\nfunction tableRows(text) {\n  return clean(text).split('\\n').filter((l) => l.trim().startsWith('|') && !/^\\|\\s*:?-/.test(l.trim())).length;\n}\n\n// Classify every page of every parsed file: section (piece), tech, annex, lots.\nfunction classify(files) {\n  const known = new Set();\n  for (const f of files) {\n    if (f.status !== 'parsed') continue;\n    for (const p of f.pages) for (const h of headings(p.text)) for (const part of h.split(/(?=\\blot\\s*n)/)) {\n      const m = part.trim().match(LOT);\n      if (m) known.add(m[1]);\n    }\n  }\n  const pages = [];\n  for (const f of files) {\n    if (f.status !== 'parsed') continue;\n    const sheet = f.kind === 'xlsx' || f.kind === 'xls';\n    let current = nameHint(f.file_name) || (sheet ? null : 'AUTRE');\n    let tech = false;\n    let lot = null;\n    let prevSection = null;\n    for (const p of f.pages) {\n      const title = titleOf(p.text);\n      if (title && title !== current) {\n        current = title;\n        tech = false;\n        lot = null;\n      }\n      let section = current;\n      if (sheet && isPriceTable(p.text)) section = 'BPDE';\n      else if (!section) section = 'AUTRE';\n      else if ((section === 'CPS' || section === 'AUTRE') && isPriceTable(p.text) && /prix/.test(norm(p.text))) section = 'BPDE';\n      else if ((section === 'CPS' || section === 'AUTRE') && prevSection === 'BPDE' && opensWithTable(p.text)) section = 'BPDE';\n      const heads = headings(p.text);\n      const annex = heads.slice(0, 2).some((h) => ANNEX.test(h));\n      const techStart = section === 'CPS' && !tech && heads.some((h) => TECH.test(h));\n      if (techStart) tech = true;\n      if (annex) tech = false;\n      const found = lotHeadings(p.text, known);\n      const lots = new Set();\n      if ((section === 'CPS' && tech) || section === 'BPDE') {\n        // the previous lot continues onto this page unless the page opens with a lot heading\n        const opensWithLot = lotHeadings(String(p.text).split('\\n').filter((l) => l.trim()).slice(0, 2).join('\\n'), known).length > 0;\n        if (lot && !opensWithLot) lots.add(lot);\n        for (const l of found) lots.add(l);\n        if (found.length) lot = found[found.length - 1];\n      }\n      prevSection = section;\n      pages.push({\n        file: f.file_name, page: p.page, label: p.label ?? String(p.page), text: p.text || '',\n        section, tech: section === 'CPS' && tech, techStart, annex, lots: [...lots],\n        lotHeading: found.length > 0, lotList: !tech && section !== 'BPDE' && found.length > 0,\n      });\n    }\n  }\n  return { pages, known: [...known].sort((a, b) => Number(a) - Number(b)) };\n}\n\nconst block = (p) => `=== ${p.file} p.${p.label} ===\\n${clean(p.text)}`;\nconst join = (pages) => pages.map(block).join('\\n\\n');\n\nfunction ranges(pages) {\n  const out = [];\n  for (const p of pages) {\n    const last = out[out.length - 1];\n    if (last && last.file === p.file && last.to + 1 === p.page) last.to = p.page;\n    else out.push({ file: p.file, from: p.page, to: p.page });\n  }\n  return out.map((r) => `${r.file} p.${r.from === r.to ? r.from : `${r.from}-${r.to}`}`);\n}\n\nfunction analysteMessage(pages, files, notRead, opts) {\n  const keep = [];\n  const bpdeRuns = {};\n  pages.forEach((p, i) => {\n    if (p.section === 'BPDE') (bpdeRuns[p.file] = bpdeRuns[p.file] || []).push(i);\n  });\n  const bpdeKeep = new Set(Object.values(bpdeRuns).flatMap((idx) => [idx[0], idx[idx.length - 1]]));\n  pages.forEach((p, i) => {\n    if (p.section === 'BPDE') {\n      if (bpdeKeep.has(i)) keep.push(p);\n    } else if (p.tech) {\n      if (p.techStart || p.lotHeading) keep.push(p);\n    } else keep.push(p);\n  });\n  // Token guard: drop the least important pages first (largest first within a tier).\n  // RC, AVIS and AVENANT pages are never dropped.\n  let selected = [...keep];\n  const dropped = [];\n  const size = () => est(join(selected));\n  const tier = (p) => {\n    if (p.section === 'AUTRE') return 0;\n    if (p.annex) return 1;\n    if (p.section === 'AE_DSH') return 2;\n    if (p.section === 'BPDE') return 3;\n    if (p.tech) return 4;\n    if (p.section === 'CPS') return 5;\n    return null; // RC, AVIS, AVENANT\n  };\n  const order = selected\n    .filter((p) => tier(p) !== null)\n    .sort((a, b) => tier(a) - tier(b) || b.text.length - a.text.length);\n  for (const p of order) {\n    if (size() <= opts.ANALYSTE_MAX_TOKENS) break;\n    selected = selected.filter((x) => x !== p);\n    dropped.push(p);\n  }\n  dropped.sort((a, b) => pages.indexOf(a) - pages.indexOf(b));\n  const leftOut = ranges(dropped);\n  const pieces = (name) => [...new Set(pages.filter((p) => p.file === name).map((p) => p.section))].join(', ');\n  const header =\n    \"Établis l'analyse complète de cet appel d'offres.\\nFichiers du dossier :\\n\" +\n    files.map((f) => `- ${f.fileName} (${f.pages} p.${f.status === 'parsed' ? `, pièces : ${pieces(f.fileName)}` : ', non lu'})`).join('\\n');\n  const footer = ['\\n=== FIN DU DOSSIER ==='];\n  if (notRead.length) footer.push('Fichiers non lus :', ...notRead.map((w) => `- ${w}`));\n  if (leftOut.length) footer.push('Pages laissées de côté (limite de taille) :', ...leftOut.map((r) => `- ${r}`));\n  return {\n    message: `${header}\\n\\n${join(selected)}\\n${footer.join('\\n')}`,\n    leftOut,\n    tokens: size(),\n  };\n}\n\nfunction lotsBatches(pages, known, opts) {\n  const tech = pages.filter((p) => p.tech);\n  const bpde = pages.filter((p) => p.section === 'BPDE');\n  const shared = pages.filter(\n    (p) =>\n      p.section === 'AVIS' ||\n      p.lotList ||\n      (p.section === 'RC' && /\\blot\\b/.test(norm(p.text)) && p.text.includes('|')),\n  );\n  const intro = \"Extrais les lots demandés de cet appel d'offres.\\n\\n\";\n  const knownLine = known.length ? ` (lots connus : ${known.join(', ')})` : '';\n  const techLots = [...new Set(tech.flatMap((p) => p.lots))].sort((a, b) => Number(a) - Number(b));\n  if (techLots.length >= 2) {\n    const common = tech.filter((p) => !p.lots.length);\n    const prefix = `${intro}${join([...shared, ...common])}\\n\\n`;\n    const out = [];\n    for (let i = 0; i < techLots.length; i += opts.LOTS_PER_CALL) {\n      const group = techLots.slice(i, i + opts.LOTS_PER_CALL);\n      const has = (p) => p.lots.some((l) => group.includes(l));\n      const own = [...tech.filter(has), ...bpde.filter(has)];\n      out.push({ batch: out.length + 1, lots: group, message: `${prefix}Lots à extraire : ${group.join(', ')}\\n\\n${join(own)}` });\n    }\n    return out;\n  }\n  const body = tech.length ? tech : pages.filter((p) => p.section === 'CPS');\n  if (est(join(body)) <= opts.LOTS_BATCH_TOKENS || !tech.length) {\n    const what = known.length >= 2 ? `tous${knownLine}` : 'tous (marché non alloti)';\n    return [{ batch: 1, lots: ['tous'], message: `${intro}${join(shared)}\\n\\nLots à extraire : ${what}\\n\\n${join([...body, ...bpde])}` }];\n  }\n  // Specifications not split by lot: page ranges; the Assembler merges partial lots.\n  const prefix =\n    `${intro}${join(shared)}\\n\\nLots à extraire : ceux dont les spécifications figurent dans les pages ci-dessous` +\n    `${knownLine}. Un lot peut continuer dans une autre partie : extrais ce qui figure ici.\\n\\n`;\n  const groups = [];\n  let cur = [];\n  let size = 0;\n  for (const p of tech) {\n    const n = est(block(p));\n    if (cur.length && size + n > opts.LOTS_BATCH_TOKENS) {\n      groups.push(cur);\n      cur = [];\n      size = 0;\n    }\n    cur.push(p);\n    size += n;\n  }\n  if (cur.length) groups.push(cur);\n  return groups.map((g, i) => ({ batch: i + 1, lots: [`pages ${ranges(g).join(', ')}`], message: `${prefix}${join(g)}` }));\n}\n\nfunction bpuBatches(pages, opts) {\n  const bpde = pages.filter((p) => p.section === 'BPDE');\n  const groups = [];\n  let cur = [];\n  let rows = 0;\n  for (const p of bpde) {\n    const n = tableRows(p.text);\n    if (cur.length && rows + n > opts.BPU_BATCH_LINES) {\n      groups.push(cur);\n      cur = [];\n      rows = 0;\n    }\n    cur.push(p);\n    rows += n;\n  }\n  if (cur.length) groups.push(cur);\n  return groups.map((g, i) => ({\n    batch: i + 1,\n    pages: ranges(g),\n    message: `Extrais les lignes de ces pages du bordereau (partie ${i + 1}/${groups.length}).\\n\\n${join(g)}`,\n  }));\n}\n\nfunction route(result, runId, opts = DEFAULTS) {\n  opts = { ...DEFAULTS, ...opts };\n  const rawFiles = result.files || [];\n  const files = rawFiles.map((f) => ({ fileName: f.file_name, pages: f.total_pages || 0, kind: f.kind, status: f.status }));\n  const notRead = rawFiles\n    .filter((f) => f.status !== 'parsed')\n    .map((f) => `${f.file_name} : non lu (${(f.error && f.error.code) || f.status})`);\n  const { pages, known } = classify(rawFiles);\n  const analyste = analysteMessage(pages, files, notRead, opts);\n  const warnings = [...notRead, ...analyste.leftOut.map((r) => `${r} : laissé de côté pour l'analyste (limite de taille)`)];\n  return {\n    runId,\n    files,\n    pagesRows: pages.map((p) => ({ runId, fileName: p.file, page: Number(p.page), section: p.section, text: p.text })),\n    analyste: { message: analyste.message, tokens: analyste.tokens },\n    lots: lotsBatches(pages, known, opts),\n    bpu: bpuBatches(pages, opts),\n    warnings,\n  };\n}\n\nreturn [{ json: route($input.first().json, $execution.id, DEFAULTS) }];\n" } },
  output: [{ runId: '1', files: [], pagesRows: [], analyste: { message: '' }, lots: [], bpu: [], warnings: [] }]
});

const pagesList = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Pages', parameters: { mode: 'runOnceForAllItems', jsCode: "return $('Router').first().json.pagesRows.map((r) => ({ json: r }));\n" } },
  output: [{ runId: '1', fileName: 'CPS.pdf', page: 1, section: 'CPS', text: '' }]
});

const savePages = node({
  type: 'n8n-nodes-base.dataTable',
  version: 1.1,
  config: {
    name: 'Enregistrer les pages',
    parameters: { resource: 'row', operation: 'insert', dataTableId: { __rl: true, mode: 'id', value: "02KNaQSapEeV0FTt", cachedResultName: 'AO Pages' }, columns: { mappingMode: 'autoMapInputData', value: {} }, options: { optimizeBulk: true } }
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
    parameters: {"agentId":{"__rl":true,"mode":"id","value":"mJKsQYpsk6Rbw5IH"},"message":"={{ $('Router').first().json.analyste.message }}","useStructuredOutput":true,"schemaType":"manual","outputSchema":"{\"type\":\"object\",\"required\":[\"ao_identity\",\"summary_paragraph\",\"risks\",\"chronologie\",\"todo_list\",\"required_documents\",\"document_classification\",\"warnings\"],\"properties\":{\"ao_identity\":{\"type\":\"object\",\"properties\":{\"objet\":{\"type\":\"string\"},\"organisme\":{\"type\":\"string\"},\"ao_reference\":{\"type\":\"string\"},\"ao_nature\":{\"type\":\"string\"},\"secteur\":{\"type\":\"string\"},\"ao_type_procedure\":{\"type\":\"string\"},\"mode_attribution\":{\"type\":\"string\"},\"mode_jugement\":{\"type\":\"string\"},\"date_soumission\":{\"type\":\"string\",\"description\":\"AAAA-MM-JJTHH:MM, séance d'ouverture des plis\"},\"lieu_livraison\":{\"type\":\"string\"},\"delai_livraison\":{\"type\":\"string\"},\"garantie\":{\"type\":\"string\"},\"estimation\":{\"type\":\"object\",\"properties\":{\"raw\":{\"type\":\"string\"},\"amount\":{\"type\":\"string\"},\"currency\":{\"type\":\"string\"}}},\"caution_provisoire\":{\"type\":\"object\",\"properties\":{\"raw\":{\"type\":\"string\"},\"amount\":{\"type\":\"string\"},\"currency\":{\"type\":\"string\"},\"validity_days\":{\"type\":\"string\"},\"electronic_allowed\":{\"type\":\"string\"}}},\"validite_offres\":{\"type\":\"string\"},\"validite_offres_jours\":{\"type\":\"string\"},\"maintenance_required\":{\"type\":\"string\"},\"formation_site_required\":{\"type\":\"string\"},\"formation_locaux_societe_required\":{\"type\":\"string\"}}},\"summary_paragraph\":{\"type\":\"string\"},\"allotissement\":{\"type\":\"string\"},\"risks\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"required\":[\"libelle\"],\"properties\":{\"libelle\":{\"type\":\"string\"},\"categorie\":{\"type\":\"string\"},\"probabilite\":{\"type\":\"string\"},\"impact\":{\"type\":\"string\"},\"gravite\":{\"type\":\"string\",\"description\":\"faible, modere, eleve ou critique\"},\"top5\":{\"type\":\"boolean\"},\"justification\":{\"type\":\"string\"},\"mitigation\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}}},\"chronologie\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"required\":[\"evenement\"],\"properties\":{\"evenement\":{\"type\":\"string\"},\"type\":{\"type\":\"string\"},\"date\":{\"type\":\"string\"},\"heure\":{\"type\":\"string\"},\"delai_jours\":{\"type\":\"string\"},\"sens\":{\"type\":\"string\"},\"par_rapport_a\":{\"type\":\"string\"},\"calculee\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}}},\"todo_list\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"required\":[\"tache\"],\"properties\":{\"tache\":{\"type\":\"string\"},\"composant\":{\"type\":\"string\"},\"echeance\":{\"type\":\"string\"},\"notes\":{\"type\":\"string\"}}}},\"required_documents\":{\"type\":\"object\",\"properties\":{\"dossier_administratif\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"item\":{\"type\":\"string\"},\"etape\":{\"type\":\"string\"},\"condition\":{\"type\":\"string\"},\"requis\":{\"type\":\"string\"},\"notes\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}}},\"dossier_technique\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"item\":{\"type\":\"string\"},\"etape\":{\"type\":\"string\"},\"condition\":{\"type\":\"string\"},\"requis\":{\"type\":\"string\"},\"notes\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}}},\"dossier_additif\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"item\":{\"type\":\"string\"},\"etape\":{\"type\":\"string\"},\"condition\":{\"type\":\"string\"},\"requis\":{\"type\":\"string\"},\"notes\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}}},\"offre_financiere\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"item\":{\"type\":\"string\"},\"etape\":{\"type\":\"string\"},\"condition\":{\"type\":\"string\"},\"requis\":{\"type\":\"string\"},\"notes\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}}},\"moyen_envoi\":{\"type\":\"array\",\"items\":{\"type\":\"string\"}}}},\"personnel_cle\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"profil\":{\"type\":\"string\"},\"exigence\":{\"type\":\"string\"},\"nombre\":{\"type\":\"string\"},\"base\":{\"type\":\"string\"},\"qualification\":{\"type\":\"string\"},\"experience_min_annees\":{\"type\":\"string\"},\"obligatoire\":{\"type\":\"string\"},\"lots\":{\"type\":\"array\",\"items\":{\"type\":\"string\"}},\"equivalence_acceptee\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}}},\"guarantees\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"type\":{\"type\":\"string\"},\"libelle\":{\"type\":\"string\"},\"montant_dhs\":{\"type\":\"string\"},\"taux_pct\":{\"type\":\"string\"},\"moment_constitution\":{\"type\":\"string\"},\"moment_liberation\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}}},\"penalties\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"libelle\":{\"type\":\"string\"},\"lot\":{\"type\":\"string\"},\"taux\":{\"type\":\"string\"},\"plafond\":{\"type\":\"string\"},\"reference\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}}},\"evaluation_criteria\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"critere\":{\"type\":\"string\"},\"note_max\":{\"type\":\"string\"},\"lot\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}}},\"evaluation\":{\"type\":\"object\",\"properties\":{\"poids_technique\":{\"type\":\"string\"},\"poids_financier\":{\"type\":\"string\"},\"seuil_technique\":{\"type\":\"string\"},\"formule_note_financiere\":{\"type\":\"string\"},\"formule_note_finale\":{\"type\":\"string\"},\"offres_anormales\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}},\"payment_terms\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"libelle\":{\"type\":\"string\"},\"valeur\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}}},\"procedural_rules\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"libelle\":{\"type\":\"string\"},\"valeur\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}}},\"service_levels\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"libelle\":{\"type\":\"string\"},\"valeur\":{\"type\":\"string\"},\"evidence\":{\"type\":\"object\",\"properties\":{\"source_filename\":{\"type\":\"string\"},\"page_number\":{\"type\":\"string\"},\"excerpt\":{\"type\":\"string\"}}}}}},\"document_classification\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"fileName\":{\"type\":\"string\"},\"pages\":{\"type\":\"string\"},\"type\":{\"type\":\"string\"},\"local_label\":{\"type\":\"string\"},\"summary_text\":{\"type\":\"string\"},\"key_findings\":{\"type\":\"array\",\"items\":{\"type\":\"string\"}},\"vigilance\":{\"type\":\"array\",\"items\":{\"type\":\"string\"}},\"informations_manquantes\":{\"type\":\"array\",\"items\":{\"type\":\"string\"}}}}},\"lots_resume\":{\"type\":\"string\",\"description\":\"1 à 3 phrases : nombre de lots, montants et cautions cumulés. Le détail des lots est extrait par un autre agent.\"},\"bpu_resume\":{\"type\":\"string\",\"description\":\"Une phrase : état du bordereau (vierge, estimation ou rempli). Les lignes sont extraites par un autre agent.\"},\"warnings\":{\"type\":\"array\",\"items\":{\"type\":\"string\"}}}}","advanced":{"enableStreaming":false,"invokeMode":"allItems","session":{"session":{"sessionIdType":"customKey","sessionKey":"={{ $execution.id }}-analyste"}}}}
  },
  output: [{ text: '', structuredOutput: {}, usage: null }]
});

const lotsList = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Lots à extraire', parameters: { mode: 'runOnceForAllItems', jsCode: "return $('Router').first().json.lots.map((r) => ({ json: r }));\n" } },
  output: [{ batch: 1, lots: ['1'], message: '' }]
});

const lotsAgent = node({
  type: 'n8n-nodes-base.messageAnAgent',
  version: 3.1,
  config: {
    name: 'Lots',
    onError: 'continueRegularOutput',
    parameters: {"agentId":{"__rl":true,"mode":"id","value":"2rJGbYXAwyzapxdC"},"message":"={{ $json.message }}","useStructuredOutput":true,"schemaType":"manual","outputSchema":"{\"type\":\"object\",\"properties\":{\"lots\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"numero_lot\":{\"type\":\"string\"},\"titre\":{\"type\":\"string\"},\"caution_provisoire_dhs\":{\"type\":\"string\"},\"estimation_dhs\":{\"type\":\"string\"},\"delai_execution_jours\":{\"type\":\"string\"},\"lieu_execution\":{\"type\":\"string\"},\"points_cles\":{\"type\":\"array\",\"items\":{\"type\":\"string\"}},\"source\":{\"type\":\"string\"},\"articles\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"numero_prix\":{\"type\":\"string\"},\"designation\":{\"type\":\"string\"},\"unite\":{\"type\":\"string\"},\"quantite_totale\":{\"type\":\"string\"},\"affectation_sites\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"site\":{\"type\":\"string\"},\"quantite\":{\"type\":\"string\"}}}},\"formation_personnes\":{\"type\":\"string\"},\"formation_jours\":{\"type\":\"string\"},\"pages_specs\":{\"type\":\"string\"},\"exigences_cles\":{\"type\":\"array\",\"items\":{\"type\":\"string\"}}}}}},\"required\":[\"numero_lot\",\"titre\",\"articles\"]}},\"non_extraits\":{\"type\":\"array\",\"items\":{\"type\":\"string\"}}},\"required\":[\"lots\",\"non_extraits\"]}","advanced":{"enableStreaming":false,"invokeMode":"perItem","session":{"session":{"sessionIdType":"customKey","sessionKey":"={{ $execution.id }}-lots-{{ $json.batch }}"}}}}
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
  config: { name: 'Parties du bordereau', parameters: { mode: 'runOnceForAllItems', jsCode: "return $('Router').first().json.bpu.map((r) => ({ json: r }));\n" } },
  output: [{ batch: 1, pages: [], message: '' }]
});

const bpuAgent = node({
  type: 'n8n-nodes-base.messageAnAgent',
  version: 3.1,
  config: {
    name: 'BPU',
    onError: 'continueRegularOutput',
    parameters: {"agentId":{"__rl":true,"mode":"id","value":"5evdb9vA1FKHD5C9"},"message":"={{ $json.message }}","useStructuredOutput":true,"schemaType":"manual","outputSchema":"{\"type\":\"object\",\"properties\":{\"lignes\":{\"type\":\"array\",\"items\":{\"type\":\"object\",\"properties\":{\"lot\":{\"type\":\"string\"},\"groupe\":{\"type\":\"string\"},\"numero\":{\"type\":\"string\"},\"parent\":{\"type\":\"string\"},\"designation\":{\"type\":\"string\"},\"unite\":{\"type\":\"string\"},\"quantite\":{\"type\":\"string\"},\"prix_unitaire\":{\"type\":\"string\"},\"prix_total\":{\"type\":\"string\"},\"source\":{\"type\":\"string\"}},\"required\":[\"designation\",\"source\"]}},\"bordereau_etat\":{\"type\":\"string\",\"enum\":[\"vierge\",\"estimation\",\"rempli\"]},\"non_extraits\":{\"type\":\"array\",\"items\":{\"type\":\"string\"}}},\"required\":[\"lignes\",\"bordereau_etat\",\"non_extraits\"]}","advanced":{"enableStreaming":false,"invokeMode":"perItem","session":{"session":{"sessionIdType":"customKey","sessionKey":"={{ $execution.id }}-bpu-{{ $json.batch }}"}}}}
  },
  output: [{ text: '', structuredOutput: { lignes: [], bordereau_etat: 'vierge', non_extraits: [] }, usage: null }]
});

const assembler = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Assembler', executeOnce: true, parameters: { mode: 'runOnceForAllItems', jsCode: "// AO · Analyse v2 — Assembler (n8n Code node logic, pure: no n8n globals).\n// Analyste output + Lots/BPU batch outputs + Router output -> result (contract 1.0, same keys\n// as v1), the HTML result page (v1's page), and rows for AO Lots / AO BPU Lines.\n// Adapted from v1-assembler.js: the two table reads are replaced by the merged batch outputs.\n\nconst arr = (v) => (Array.isArray(v) ? v : v ? [v] : []);\nconst parseText = (raw) => {\n  raw = String(raw || '');\n  return JSON.parse(raw.slice(raw.indexOf('{'), raw.lastIndexOf('}') + 1));\n};\nconst errText = (e) => (typeof e === 'string' ? e : (e && (e.message || e.description)) || JSON.stringify(e));\n\n// One Message-an-Agent item -> { ok, value | error }.\nfunction agentValue(json) {\n  json = json || {};\n  if (json.error) return { ok: false, error: errText(json.error) };\n  if (json.structuredOutput && typeof json.structuredOutput === 'object') return { ok: true, value: json.structuredOutput };\n  try {\n    return { ok: true, value: parseText(json.text || json.output) };\n  } catch (err) {\n    return { ok: false, error: `réponse illisible : ${String(json.text || '').slice(0, 200)}` };\n  }\n}\n\nconst blank = (v) => v === undefined || v === null || v === '' || (Array.isArray(v) && !v.length);\nconst splitList = (v) => (typeof v === 'string' ? v.split(/\\s*;\\s*/).filter(Boolean) : arr(v));\n\nfunction mergeLot(a, b) {\n  const out = { ...a };\n  for (const [k, v] of Object.entries(b)) {\n    if (k === 'articles' || k === 'points_cles') continue;\n    if (blank(out[k]) && !blank(v)) out[k] = v;\n  }\n  out.points_cles = [...new Set([...splitList(a.points_cles), ...splitList(b.points_cles)])];\n  const arts = new Map();\n  for (const ar of [...arr(a.articles), ...arr(b.articles)]) {\n    const key = `${ar.numero_prix || ''}|${String(ar.designation || '').toLowerCase()}`;\n    arts.set(key, arts.has(key) ? mergeLot(arts.get(key), ar) : { ...ar });\n  }\n  out.articles = [...arts.values()];\n  return out;\n}\n\nfunction assemble({ analyste, lotsBatches, bpuBatches, router, runId }) {\n  const an = agentValue(analyste);\n  const a = an.ok ? { ...an.value } : { warnings: [`Réponse de l'Analyste illisible ou en erreur : ${an.error}`] };\n  a.warnings = [...arr(a.warnings), ...arr(router.warnings)];\n\n  const lotMap = new Map();\n  for (const item of arr(lotsBatches)) {\n    const r = agentValue(item.json);\n    if (!r.ok) {\n      a.warnings.push(`Lots ${arr(item.lots).join(', ') || `partie ${item.batch}`} : extraction échouée (${r.error})`);\n      continue;\n    }\n    for (const l of arr(r.value.lots)) {\n      if (!l || blank(l.numero_lot)) continue;\n      for (const ar of arr(l.articles)) for (const f of ['exigences_cles', 'points_cles']) if (typeof ar[f] === 'string') ar[f] = splitList(ar[f]);\n      const key = String(l.numero_lot).trim();\n      lotMap.set(key, lotMap.has(key) ? mergeLot(lotMap.get(key), l) : mergeLot({}, l));\n    }\n    a.warnings.push(...arr(r.value.non_extraits));\n  }\n  const lots = [...lotMap.values()].sort((x, y) => (Number(x.numero_lot) || 0) - (Number(y.numero_lot) || 0));\n  if (!lots.length) a.warnings.push('Aucun lot extrait.');\n\n  const bpuMap = new Map();\n  const etats = new Set();\n  for (const item of arr(bpuBatches)) {\n    const r = agentValue(item.json);\n    if (!r.ok) {\n      a.warnings.push(`BPU partie ${item.batch} : extraction échouée (${r.error})`);\n      continue;\n    }\n    if (r.value.bordereau_etat) etats.add(r.value.bordereau_etat);\n    for (const l of arr(r.value.lignes)) {\n      if (!l || (!l.designation && !l.numero)) continue;\n      bpuMap.set([l.lot, l.groupe, l.numero, l.designation].join('|'), {\n        lot: l.lot ?? '', groupe: l.groupe ?? '', numero: l.numero ?? '', parent: l.parent ?? '',\n        designation: l.designation ?? '', unite: l.unite ?? '', quantite: l.quantite ?? '',\n        prix_unitaire: l.prix_unitaire ?? '', prix_total: l.prix_total ?? '', source: l.source ?? '',\n      });\n    }\n    a.warnings.push(...arr(r.value.non_extraits));\n  }\n  const bpu = [...bpuMap.values()].sort((x, y) => (Number(x.lot) || 0) - (Number(y.lot) || 0) || (Number(x.numero) || 0) - (Number(y.numero) || 0));\n  if (blank(a.lots_resume)) a.lots_resume = `${lots.length} lots extraits.`;\n  if (blank(a.bpu_resume)) a.bpu_resume = `Bordereau : ${bpu.length} lignes extraites${etats.size ? ` (état : ${[...etats].join(', ')})` : ''}.`;\n\n  const usage = {\n    analyste: (analyste || {}).usage || null,\n    lots: arr(lotsBatches).map((i) => (i.json || {}).usage || null),\n    bpu: arr(bpuBatches).map((i) => (i.json || {}).usage || null),\n  };\n  const result = { schema_version: '1.0', generated_at: new Date().toISOString(), run_id: runId, files: router.files, ...a, lots, bpu, usage };\n\n  // ---------- HTML (v1 page) ----------\n  const txt = (v) => (v === undefined || v === null ? '' : typeof v !== 'object' ? String(v) : Array.isArray(v) ? v.map(txt).join(' ; ') : Object.values(v).map(txt).filter(Boolean).join(' · '));\n  const e = (v) => txt(v).replace(/[&<>\"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '\"': '&quot;' }[c]));\n  const ev = (x) => { x = x || {}; if (!x.excerpt && !x.source_filename) return ''; return `<div class=\"ev\">« ${e(x.excerpt)} » <span>${e(x.source_filename)}${x.page_number ? ' p.' + e(x.page_number) : ''}</span></div>`; };\n  const table = (rows, cols) => rows.length ? `<table><tr>${cols.map((c) => `<th>${e(c[0])}</th>`).join('')}</tr>${rows.map((r) => `<tr>${cols.map((c) => `<td>${typeof c[1] === 'function' ? c[1](r) : e(r[c[1]])}</td>`).join('')}</tr>`).join('')}</table>` : '<p class=\"vide\">Rien dans le dossier.</p>';\n  const id = a.ao_identity || {};\n  const sev = { critique: 4, eleve: 3, modere: 2, faible: 1 };\n  const risks = arr(a.risks).slice().sort((x, y) => (sev[y.gravite] || 0) - (sev[x.gravite] || 0) || (y.probabilite * y.impact || 0) - (x.probabilite * x.impact || 0));\n  const riskCard = (r) => `<div class=\"risk g-${e(r.gravite)}\"><b>${e(r.libelle)}</b> <span class=\"tag\">${e(r.gravite)} · ${e(r.categorie)} · P${e(r.probabilite)}×I${e(r.impact)}</span><p>${e(r.justification)}</p>${r.mitigation ? `<p><i>Parade :</i> ${e(r.mitigation)}</p>` : ''}${ev(r.evidence)}</div>`;\n  const fmtDate = (c) => [c.date, c.heure].filter(Boolean).join(' ') || (c.delai_jours ? `${c.delai_jours} j ${c.sens || ''} ${c.par_rapport_a || ''}` : '');\n  const docs = a.required_documents || {};\n  const dossiers = [['dossier_administratif', 'Dossier administratif'], ['dossier_technique', 'Dossier technique'], ['dossier_additif', 'Dossier additif'], ['offre_financiere', 'Offre financière']];\n  const kv = (rows) => table(arr(rows), [['Point', 'libelle'], ['Valeur', 'valeur'], ['Source', (r) => ev(r.evidence)]]);\n  const evl = a.evaluation || {};\n  // The agent points to the spec pages ('fichier p.A-B'); the original text is shown from the Router's pages.\n  const allPages = arr(router.pagesRows);\n  const specPages = (ref) => {\n    const m = String(ref || '').match(/^(.*?)\\s*p\\.?\\s*(\\d+)(?:\\s*[-–à]+\\s*(\\d+))?/i);\n    if (!m) return '';\n    const f = m[1].replace(/[,;:\\s]+$/, '').trim(), from = +m[2], to = +(m[3] || m[2]);\n    const ps = allPages.filter((p) => p.fileName === f && p.page >= from && p.page <= to);\n    return ps.length ? `<details><summary>Descriptif technique (${e(ref)})</summary><pre class=\"spec\">${e(ps.map((p) => p.text).join('\\n\\n'))}</pre></details>` : `<p class=\"vide\">Descriptif : ${e(ref)}</p>`;\n  };\n  const bpuByLot = bpu.reduce((m, l) => ((m[l.lot || '1'] = m[l.lot || '1'] || []).push(l), m), {});\n  const sections = [\n    ['synthese', 'Synthèse', `<dl>${[['Référence', id.ao_reference], ['Objet', id.objet], ['Maître d\\'ouvrage', id.organisme], ['Nature', id.ao_nature], ['Procédure', id.ao_type_procedure], ['Mode d\\'attribution', id.mode_attribution], ['Jugement', id.mode_jugement], ['Remise / ouverture des plis', id.date_soumission], ['Estimation', (id.estimation || {}).raw], ['Caution provisoire', (id.caution_provisoire || {}).raw], ['Validité des offres', id.validite_offres], ['Lieu', id.lieu_livraison], ['Délai', id.delai_livraison], ['Garantie', id.garantie], ['Allotissement', a.allotissement]].filter((x) => x[1]).map((x) => `<dt>${e(x[0])}</dt><dd>${e(x[1])}</dd>`).join('')}</dl><p class=\"resume\">${e(a.summary_paragraph).replace(/\\*([^*]+)\\*/g, '<mark>$1</mark>')}</p>`],\n    ['risques', `Risques (${risks.length})`, risks.length ? risks.slice(0, 5).map(riskCard).join('') + (risks.length > 5 ? `<details><summary>Autres risques (${risks.length - 5})</summary>${risks.slice(5).map(riskCard).join('')}</details>` : '') : '<p class=\"vide\">Aucun risque fondé sur le dossier.</p>'],\n    ['calendrier', 'Calendrier', table(arr(a.chronologie), [['Événement', 'evenement'], ['Date', (c) => e(fmtDate(c)) + (c.calculee === 'oui' ? ' <span class=\"tag\">calculée</span>' : '')], ['Source', (c) => ev(c.evidence)]])],\n    ['taches', 'Tâches', table(arr(a.todo_list), [['Composant', 'composant'], ['Tâche', (r) => e(r.tache || r.action || r.content || r.libelle)], ['Échéance', 'echeance'], ['Notes', 'notes']])],\n    ['pieces', 'Pièces à fournir', dossiers.map(([k, t]) => `<h3>${t}</h3>` + table(arr(docs[k]), [['Pièce', 'item'], ['Étape', 'etape'], ['Condition', 'condition'], ['Requis', 'requis'], ['Notes', 'notes']])).join('') + (arr(docs.moyen_envoi).length ? `<h3>Moyens d'envoi</h3><ul>${arr(docs.moyen_envoi).map((m) => `<li>${e(m)}</li>`).join('')}</ul>` : '')],\n    ['personnel', 'Personnel', table(arr(a.personnel_cle), [['Profil', 'profil'], ['Exigence', 'exigence'], ['Nombre', 'nombre'], ['Qualification', 'qualification'], ['Expérience (ans)', 'experience_min_annees'], ['Source', (r) => ev(r.evidence)]])],\n    ['evaluation', 'Évaluation', table(arr(a.evaluation_criteria), [['Critère', 'critere'], ['Note max', 'note_max'], ['Lot', 'lot'], ['Source', (r) => ev(r.evidence)]]) + `<dl>${[['Poids technique', evl.poids_technique], ['Poids financier', evl.poids_financier], ['Seuil technique', evl.seuil_technique], ['Formule note financière', evl.formule_note_financiere], ['Formule note finale', evl.formule_note_finale], ['Offres anormales', evl.offres_anormales]].filter((x) => x[1]).map((x) => `<dt>${e(x[0])}</dt><dd>${e(x[1])}</dd>`).join('')}</dl>${ev(evl.evidence)}`],\n    ['garanties', 'Garanties et pénalités', '<h3>Garanties</h3>' + table(arr(a.guarantees), [['Type', 'type'], ['Libellé', 'libelle'], ['Montant (DH)', 'montant_dhs'], ['Taux %', 'taux_pct'], ['Constitution', 'moment_constitution'], ['Libération', 'moment_liberation'], ['Source', (r) => ev(r.evidence)]]) + '<h3>Pénalités</h3>' + table(arr(a.penalties), [['Pénalité', 'libelle'], ['Lot', 'lot'], ['Taux', 'taux'], ['Plafond', 'plafond'], ['Article', 'reference'], ['Source', (r) => ev(r.evidence)]])],\n    ['conditions', 'Conditions', '<h3>Paiement</h3>' + kv(a.payment_terms) + '<h3>Procédure</h3>' + kv(a.procedural_rules) + '<h3>Niveaux de service</h3>' + kv(a.service_levels)],\n    ['lots', `Lots (${lots.length})`, (a.lots_resume ? `<p>${e(a.lots_resume)}</p>` : '') + (lots.length ? lots.map((l) => `<details><summary>Lot ${e(l.numero_lot)} — ${e(l.titre || l.titre_lot)}</summary><dl>${[['Caution provisoire (DH)', l.caution_provisoire_dhs], ['Estimation (DH)', l.estimation_dhs], ['Délai (jours)', l.delai_execution_jours], ['Lieu', l.lieu_execution], ['Source', l.source]].filter((x) => x[1]).map((x) => `<dt>${e(x[0])}</dt><dd>${e(x[1])}</dd>`).join('')}</dl>${arr(l.points_cles).length ? `<ul>${arr(l.points_cles).map((p) => `<li>${e(p)}</li>`).join('')}</ul>` : ''}${arr(l.articles).map((ar) => `<h4>Prix ${e(ar.numero_prix)} — ${e(ar.designation)} (${e(ar.quantite_totale)} ${e(ar.unite)})</h4>${arr(ar.exigences_cles).length ? `<b>Exigences clés</b><ul>${arr(ar.exigences_cles).map((x) => `<li>${e(x)}</li>`).join('')}</ul>` : ''}${ar.pages_specs ? specPages(ar.pages_specs) : ''}`).join('')}</details>`).join('') : '<p class=\"vide\">Aucun lot extrait.</p>')],\n    ['bordereau', `Bordereau des prix (${bpu.length} lignes)`, (a.bpu_resume ? `<p>${e(a.bpu_resume)}</p>` : '') + (bpu.length ? Object.entries(bpuByLot).map(([lot, ls]) => `<details><summary>Lot ${e(lot)} — ${ls.length} lignes</summary>${table(ls, [['N°', 'numero'], ['Groupe', 'groupe'], ['Désignation', 'designation'], ['Unité', 'unite'], ['Qté', 'quantite'], ['PU', 'prix_unitaire'], ['Total', 'prix_total'], ['Source', 'source']])}</details>`).join('') : '<p class=\"vide\">Aucune ligne extraite.</p>')],\n    ['documents', 'Documents', arr(a.document_classification).map((d) => `<div class=\"doc\"><b>${e(d.fileName)}</b> <span class=\"tag\">${e(d.type)} · p.${e(d.pages)}</span><div>${e(d.local_label)}</div><p>${e(d.summary_text)}</p>${arr(d.key_findings).length ? `<ul>${arr(d.key_findings).map((x) => `<li>${e(typeof x === 'string' ? x : JSON.stringify(x))}</li>`).join('')}</ul>` : ''}${arr(d.vigilance).length ? `<p><b>Vigilance</b></p><ul>${arr(d.vigilance).map((x) => `<li>${e(x)}</li>`).join('')}</ul>` : ''}${arr(d.informations_manquantes).length ? `<p class=\"vide\">Absent de cette pièce : ${arr(d.informations_manquantes).map(e).join(' ; ')}</p>` : ''}</div>`).join('') || '<p class=\"vide\">—</p>'],\n    ['avertissements', `Avertissements (${arr(a.warnings).length})`, arr(a.warnings).length ? `<ul>${arr(a.warnings).map((w) => `<li>${e(w)}</li>`).join('')}</ul>` : '<p class=\"vide\">Aucun.</p>'],\n  ];\n  const css = `body{font:14px/1.5 system-ui,sans-serif;margin:0;color:#1f2937;background:#f8fafc}nav{position:sticky;top:0;background:#0f172a;padding:8px 12px;display:flex;flex-wrap:wrap;gap:4px 12px;z-index:1}nav a{color:#e2e8f0;text-decoration:none;font-size:13px}main{max-width:1100px;margin:auto;padding:16px}section{background:#fff;border:1px solid #e5e7eb;border-radius:8px;padding:12px 16px;margin:12px 0}h1{font-size:20px}h2{font-size:17px;border-bottom:2px solid #e5e7eb;padding-bottom:4px}h3{font-size:15px;margin:12px 0 4px}table{border-collapse:collapse;width:100%;font-size:13px}th,td{border:1px solid #e5e7eb;padding:4px 6px;text-align:left;vertical-align:top}th{background:#f1f5f9}dl{display:grid;grid-template-columns:220px 1fr;gap:2px 12px}dt{font-weight:600;color:#475569}.ev{font-size:12px;color:#475569;font-style:italic}.ev span{font-style:normal;color:#64748b}.tag{font-size:11px;background:#e2e8f0;border-radius:4px;padding:1px 5px}.risk{border-left:4px solid #94a3b8;padding:4px 10px;margin:8px 0}.g-critique{border-color:#dc2626}.g-eleve{border-color:#ea580c}.g-modere{border-color:#ca8a04}.g-faible{border-color:#16a34a}.vide{color:#94a3b8}mark{background:#fef08a}summary{cursor:pointer;font-weight:600;margin:6px 0}.doc{border-bottom:1px solid #f1f5f9;padding:6px 0}.spec{white-space:pre-wrap;font:12px/1.45 ui-monospace,monospace;background:#f8fafc;border:1px solid #e5e7eb;padding:8px;max-height:480px;overflow:auto}`;\n  const html = `<!doctype html><html lang=\"fr\"><head><meta charset=\"utf-8\"><title>Analyse AO ${e(id.ao_reference)}</title><style>${css}</style></head><body><nav>${sections.map(([k, t]) => `<a href=\"#${k}\">${e(t)}</a>`).join('')}</nav><main><h1>${e(id.ao_reference)} — ${e(id.objet)}</h1>${sections.map(([k, t, body]) => `<section id=\"${k}\"><h2>${e(t)}</h2>${body}</section>`).join('')}<p class=\"vide\">Run ${e(runId)} · ${e(result.generated_at)}</p></main></body></html>`;\n\n  return {\n    runId,\n    html,\n    result_json: JSON.stringify(result),\n    files: JSON.stringify(result.files),\n    lotsRows: lots.map((l) => ({ runId, numero_lot: String(l.numero_lot), titre: String(l.titre || l.titre_lot || ''), lot_json: JSON.stringify(l) })),\n    bpuRows: bpu.map((l) => ({ runId, lot: String(l.lot), groupe: String(l.groupe), numero: String(l.numero), parent: String(l.parent), designation: String(l.designation), unite: String(l.unite), quantite: String(l.quantite), prix_unitaire: String(l.prix_unitaire), prix_total: String(l.prix_total), source: String(l.source) })),\n  };\n}\n\nconst router = $('Router').first().json;\nconst wrap = (name, batches) => {\n  let items = [];\n  try { items = $(name).all(); } catch (err) { items = []; }\n  return items.map((it, i) => ({ batch: (batches[i] || {}).batch ?? i + 1, lots: (batches[i] || {}).lots, json: it.json }));\n};\nconst out = assemble({\n  analyste: $('Analyste').first().json,\n  lotsBatches: wrap('Lots', router.lots),\n  bpuBatches: $('BPU').isExecuted ? wrap('BPU', router.bpu) : [],\n  router,\n  runId: router.runId,\n});\nreturn [{ json: { ...out, status: 'ok', error: '' } }];\n" } },
  output: [{ runId: '1', html: '', result_json: '{}', files: '[]', lotsRows: [], bpuRows: [], status: 'ok', error: '' }]
});

const lotsRows = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Lignes AO Lots', parameters: { mode: 'runOnceForAllItems', jsCode: "return $('Assembler').first().json.lotsRows.map((r) => ({ json: r }));\n" } },
  output: [{ runId: '1', numero_lot: '1', titre: '', lot_json: '{}' }]
});

const saveLots = node({
  type: 'n8n-nodes-base.dataTable',
  version: 1.1,
  config: {
    name: 'Enregistrer les lots',
    parameters: { resource: 'row', operation: 'insert', dataTableId: { __rl: true, mode: 'id', value: "k2C9uOXUIUtjTR0j", cachedResultName: 'AO Lots' }, columns: { mappingMode: 'autoMapInputData', value: {} }, options: { optimizeBulk: true } }
  },
  output: [{}]
});

const bpuRows = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Lignes AO BPU', parameters: { mode: 'runOnceForAllItems', jsCode: "return $('Assembler').first().json.bpuRows.map((r) => ({ json: r }));\n" } },
  output: [{ runId: '1', lot: '1', groupe: '', numero: '1', parent: '', designation: '', unite: '', quantite: '', prix_unitaire: '', prix_total: '', source: '' }]
});

const saveBpu = node({
  type: 'n8n-nodes-base.dataTable',
  version: 1.1,
  config: {
    name: 'Enregistrer le BPU',
    parameters: { resource: 'row', operation: 'insert', dataTableId: { __rl: true, mode: 'id', value: "Zb2dy5vYShcNqTGs", cachedResultName: 'AO BPU Lines' }, columns: { mappingMode: 'autoMapInputData', value: {} }, options: { optimizeBulk: true } }
  },
  output: [{}]
});

const failure = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Erreur', executeOnce: true, parameters: { mode: 'runOnceForAllItems', jsCode: "const j = $json || {};\nconst esc = (s) => String(s ?? '').replace(/[&<>\"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '\"': '&quot;' }[c]));\nlet stage = 'doc-intel';\nlet reason;\nif (j.status === 'failed') reason = (j.error && (j.error.code + ' — ' + j.error.message)) || 'échec';\nelse if (j.error) { stage = 'doc-intel (envoi du dossier)'; reason = typeof j.error === 'string' ? j.error : (j.error.message || JSON.stringify(j.error)); }\nelse reason = \"délai d'attente dépassé (20 min)\";\nconst message = stage + ' : ' + reason;\nconst html = '<!doctype html><html lang=\"fr\"><head><meta charset=\"utf-8\"><title>Analyse impossible</title></head>'\n  + '<body style=\"font:15px/1.5 system-ui,sans-serif;max-width:760px;margin:40px auto;padding:0 16px\">'\n  + '<h1>Analyse impossible</h1><p><b>Étape :</b> ' + esc(stage) + '</p><p><b>Raison :</b> ' + esc(reason) + '</p>'\n  + '<p>Run ' + esc($execution.id) + '</p></body></html>';\nreturn [{ json: { runId: $execution.id, files: '[]', status: 'error', result_json: '', error: message, html } }];\n" } },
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
      dataTableId: { __rl: true, mode: 'id', value: "DrTHcu0A4QJ4wl2Y", cachedResultName: 'AO Results' },
      columns: {
        mappingMode: 'defineBelow',
        value: {"runId":"={{ $json.runId }}","files":"={{ $json.files }}","status":"={{ $json.status }}","result_json":"={{ $json.result_json }}","error":"={{ $json.error }}"},
        schema: [{"id":"runId","displayName":"runId","required":false,"defaultMatch":false,"display":true,"type":"string","canBeUsedToMatch":true},{"id":"files","displayName":"files","required":false,"defaultMatch":false,"display":true,"type":"string","canBeUsedToMatch":true},{"id":"status","displayName":"status","required":false,"defaultMatch":false,"display":true,"type":"string","canBeUsedToMatch":true},{"id":"result_json","displayName":"result_json","required":false,"defaultMatch":false,"display":true,"type":"string","canBeUsedToMatch":true},{"id":"error","displayName":"error","required":false,"defaultMatch":false,"display":true,"type":"string","canBeUsedToMatch":true}]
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
  .add(routerNode)
  .to(pagesList)
  .to(savePages)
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
