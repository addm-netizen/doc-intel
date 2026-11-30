// A synthetic doc-intel schema-2 result shaped like a real Moroccan tender dossier.
// No customer content.

const page = (n, text, label) => ({ page: n, label: label ?? String(n), text });
const file = (name, pages, extra = {}) => ({
  file_name: name,
  path: `AO/${name}`,
  kind: name.endsWith('.xlsx') ? 'xlsx' : 'pdf',
  status: 'parsed',
  error: null,
  total_pages: pages.length,
  pages,
  markdown: pages.map((p) => p.text).join('\n\n-----\n\n'),
  warnings: [],
  ...extra,
});

const priceTable = (lot, from, count) => {
  const rows = ['| N° | Désignation | Unité | Quantité | Prix unitaire | Prix total |', '|---|---|---|---|---|---|'];
  for (let i = 0; i < count; i++) rows.push(`| ${from + i} | ARTICLE ${lot}-${from + i} | U | ${i + 1} |  |  |`);
  return `**Lot ${lot} : Fournitures du lot ${lot}**\n\n${rows.join('\n')}`;
};

export function syntheticResult({ bpuRowsPerLot = 6 } = {}) {
  const avis = file('1-AVIS FR.pdf', [
    page(1, "# AVIS D'APPEL D'OFFRES OUVERT N° 12/2026\n\nLe 09/07/2026 à 10h il sera procédé à l'ouverture des plis.\n\n| Lot | Objet | Caution |\n|---|---|---|\n| 1 | Radiologie | 10 000 |\n| 2 | Stérilisation | 8 000 |\n| 3 | Mobilier | 5 000 |\n| 4 | Literie | 4 000 |"),
  ]);
  const rc = file('4-RC.pdf', [
    page(1, '# RÈGLEMENT DE CONSULTATION\n\nArticle 1 : objet du règlement.'),
    page(2, 'Article 10 : critères d\'évaluation des offres. Note technique 70, note financière 30.'),
  ]);
  const cpsPages = [
    page(1, '# CAHIER DES PRESCRIPTIONS SPÉCIALES\n\nCHAPITRE I : CLAUSES ADMINISTRATIVES\n\nArticle 1 : objet du marché.'),
    page(2, 'Article 5 : délai d\'exécution 90 jours. Article 6 : pénalités 1/1000 par jour.'),
    page(3, '# CHAPITRE II : SPÉCIFICATIONS TECHNIQUES\n\nPrescriptions générales applicables à tous les lots.'),
  ];
  let n = 4;
  for (let lot = 1; lot <= 4; lot++) {
    cpsPages.push(page(n++, `# Lot n° ${lot} : Fournitures du lot ${lot}\n\nArticle ${lot}.1 : caractéristiques détaillées.`));
    cpsPages.push(page(n++, `Suite des exigences techniques du lot ${lot} : puissance, dimensions, normes.`));
  }
  cpsPages.push(page(n++, '# ANNEXE 1 : MODÈLE DE PV DE RÉCEPTION\n\nModèle à remplir.'));
  const cps = file('3-CPS.pdf', cpsPages);
  const bpde = file('7-BPDE lot 1 a 4.pdf', [
    page(1, `# BORDEREAU DES PRIX - DÉTAIL ESTIMATIF\n\n${priceTable(1, 1, bpuRowsPerLot)}`),
    page(2, priceTable(2, 1, bpuRowsPerLot)),
    page(3, priceTable(3, 1, bpuRowsPerLot)),
    page(4, `${priceTable(4, 1, bpuRowsPerLot)}\n\n**TOTAL HT**\n\n**MONTANT DE TVA 20%**\n\n**TOTAL TTC**`),
  ]);
  const ae = file('6-AE.pdf', [page(1, "# ACTE D'ENGAGEMENT\n\nJe soussigné...")]);
  const excel = file(
    'BPU complémentaire.xlsx',
    [page(1, '## Feuil1\n\n| N° | Désignation | Unité | Quantité |\n| --- | --- | --- | --- |\n| 1 | CABLE | ml | 100 |', 'Feuil1')],
    { kind: 'xlsx' },
  );
  const skipped = {
    file_name: 'notes.txt', path: 'AO/notes.txt', kind: 'unsupported', status: 'skipped',
    error: { code: 'unsupported_type', message: 'unsupported type' }, total_pages: 0, pages: [],
    markdown: '', warnings: [],
  };
  const files = [avis, rc, cps, bpde, ae, excel, skipped];
  return {
    job_id: 'job_synth', schema: '2', metadata: {},
    document: { filename: 'AO.zip', kind: 'zip', total_pages: files.reduce((s, f) => s + f.total_pages, 0) },
    files, chunks: [], markdown: '', warnings: [], stats: { files: files.length, parsed: 6, chunks: 0 },
  };
}
