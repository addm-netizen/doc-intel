// Builds dist/ao-read.workflow.js: the Code-node bodies in code/*.js are inlined as JSON strings
// (the n8n SDK parser does not accept template literals). Run: node build.mjs
import fs from 'node:fs';
const here = new URL('.', import.meta.url);
let s = fs.readFileSync(new URL('ao-read.workflow.src.js', here), 'utf8');
s = s.replace(/CODE_([A-Z_]+)/g, (m, k) => JSON.stringify(fs.readFileSync(new URL('code/' + k.toLowerCase().replace('_', '-') + '.js', here), 'utf8')));
fs.mkdirSync(new URL('dist/', here), { recursive: true });
fs.writeFileSync(new URL('dist/ao-read.workflow.js', here), s);
console.log('wrote dist/ao-read.workflow.js', s.length);
