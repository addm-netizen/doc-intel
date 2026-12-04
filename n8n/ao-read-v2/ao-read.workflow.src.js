import { workflow, node, trigger, ifElse, languageModel, outputParser, embeddings, documentLoader, textSplitter, newCredential, expr } from '@n8n/workflow-sdk';

// AO · Read v2 (step text): one run per AO, started once by the helper's push, never by a timer.
// zip -> IDP /v1/parse (output=both) -> Gemini types the files from names + headings -> markdown to ao_texts
// -> chunks embedded (Qwen text-embedding-v4, 768) into the PGVector store ao_chunks_vs -> stage_finish.
// Any failing node goes to Fail (stage_finish ok=false with the node name and reason). Nothing retries by itself.
// Source of dist/ao-read.workflow.js: CODE_* are replaced by code/*.js (node build.mjs).

const IDP = 'https://marouanecarmed--doc-intel-web.us-east.modal.run';
const HELPER = { postgres: { id: 'msg8Sy4DRcTKHrYN', name: 'IAMP helper' } };
const INDEX = { postgres: { id: '3gZXQ6B66SW0CkQj', name: 'IAMP index' } };
const NANO = { httpBearerAuth: { id: 'DBeRMOJ04pmkVgGP', name: 'nano-1' } };

const push = trigger({
  type: 'n8n-nodes-base.webhook',
  version: 2.1,
  config: {
    name: 'Push',
    parameters: { httpMethod: 'POST', path: 'ao-read', authentication: 'headerAuth', options: {} },
    credentials: { httpHeaderAuth: { id: 'J4VBM392IChJt71e', name: 'X-IAMP-Key' } }
  }
});

const claim = node({
  type: 'n8n-nodes-base.postgres',
  version: 2.6,
  config: {
    name: 'Claim',
    parameters: {
      operation: 'executeQuery',
      query: "select public.stage_claim('text', $1, $2, $3) as job, extract(epoch from clock_timestamp())::float8 as t0;",
      options: { queryReplacement: expr("{{ ['R-' + $execution.id, $json.body.ref, $json.body.org] }}") }
    },
    credentials: HELPER
  }
});

const claimed = ifElse({
  version: 2.2,
  config: {
    name: 'Claimed ?',
    parameters: {
      conditions: {
        options: { caseSensitive: true, leftValue: '', typeValidation: 'loose' },
        conditions: [{ leftValue: expr('{{ !!($json.job && $json.job.ref_consultation) }}'), rightValue: '', operator: { type: 'boolean', operation: 'true', singleValue: true } }],
        combinator: 'and'
      },
      options: {}
    }
  }
});

const ao = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.4,
  config: {
    name: 'AO',
    retryOnFail: true,
    maxTries: 3,
    waitBetweenTries: 3000,
    onError: 'continueErrorOutput',
    parameters: {
      method: 'POST',
      url: 'https://bbwpjwifksruqqgeguxl.supabase.co/rest/v1/rpc/n8n_get_pmmp_ao_by_spine',
      authentication: 'genericCredentialType',
      genericAuthType: 'httpCustomAuth',
      sendBody: true,
      specifyBody: 'json',
      jsonBody: expr('{{ JSON.stringify({ p_payload: { ref_consultation: $json.job.ref_consultation, org_acronyme: $json.job.org_acronyme } }) }}'),
      options: { timeout: 30000 }
    },
    credentials: { httpCustomAuth: { id: '8Fg3zX21Zld5VxWX', name: 'IAMP platform' } }
  }
});

const zip = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.4,
  config: {
    name: 'Zip',
    retryOnFail: true,
    maxTries: 2,
    waitBetweenTries: 3000,
    onError: 'continueErrorOutput',
    parameters: {
      url: 'https://bbwpjwifksruqqgeguxl.supabase.co/functions/v1/run-alert-rules/download-dce',
      authentication: 'genericCredentialType',
      genericAuthType: 'httpHeaderAuth',
      sendQuery: true,
      queryParameters: { parameters: [{ name: 'path', value: expr("{{ $json.dce_storage_path || '' }}") }] },
      options: { response: { response: { responseFormat: 'file', outputPropertyName: 'zip' } }, timeout: 120000 }
    },
    credentials: { httpHeaderAuth: { id: 'uiQmUyfnlFB7snGS', name: 'X-N8N-SECRET' } }
  }
});

// One IDP call for the whole DCE: it opens nested ZIPs and every document type, and returns chunks + markdown.
const idp = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.4,
  config: {
    name: 'IDP',
    retryOnFail: true,
    maxTries: 2,
    waitBetweenTries: 5000,
    onError: 'continueErrorOutput',
    parameters: {
      method: 'POST',
      url: IDP + '/v1/parse',
      authentication: 'genericCredentialType',
      genericAuthType: 'httpBearerAuth',
      sendHeaders: true,
      headerParameters: { parameters: [{ name: 'Idempotency-Key', value: expr("{{ 'ao-read-' + $('Claim').first().json.job.ref_consultation + '-' + $('Claim').first().json.job.org_acronyme + '-' + $execution.id }}") }] },
      sendBody: true,
      contentType: 'multipart-form-data',
      bodyParameters: { parameters: [
        { parameterType: 'formBinaryData', name: 'file', inputDataFieldName: 'zip' },
        { name: 'output', value: 'both' },
        { name: 'wait', value: '110' }
      ] },
      options: { timeout: 140000 }
    },
    credentials: NANO
  }
});

// The IDP answers 202 {job_id} when parsing takes longer than the wait field: poll every 15 s, at most 20 times (~5 min).
const parsed = ifElse({
  version: 2.2,
  config: {
    name: 'Parsed ?',
    parameters: {
      conditions: {
        options: { caseSensitive: true, leftValue: '', typeValidation: 'loose' },
        conditions: [{ leftValue: expr('{{ Array.isArray($json.files) || $runIndex >= 20 }}'), rightValue: '', operator: { type: 'boolean', operation: 'true', singleValue: true } }],
        combinator: 'and'
      },
      options: {}
    }
  }
});

const wait15 = node({ type: 'n8n-nodes-base.wait', version: 1.1, config: { name: 'Wait 15 s', parameters: { amount: 15 } } });

const poll = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.4,
  config: {
    name: 'Poll',
    retryOnFail: true,
    maxTries: 2,
    waitBetweenTries: 3000,
    onError: 'continueErrorOutput',
    parameters: {
      url: expr("{{ 'https://marouanecarmed--doc-intel-web.us-east.modal.run/v1/parse/' + $json.job_id }}"),
      authentication: 'genericCredentialType',
      genericAuthType: 'httpBearerAuth',
      options: { timeout: 60000 }
    },
    credentials: NANO
  }
});

const docs = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Docs', onError: 'continueErrorOutput', parameters: { jsCode: CODE_DOCS } }
});

const gemini = languageModel({
  type: '@n8n/n8n-nodes-langchain.lmChatGoogleGemini',
  version: 1.2,
  config: {
    name: 'Gemini Flash Lite',
    parameters: { modelName: 'models/gemini-3.5-flash-lite', options: { temperature: 0, maxOutputTokens: 4096 } },
    credentials: { googlePalmApi: newCredential('Gemini') }
  }
});

const place = { type: 'array', items: { type: 'object', properties: { file: { type: 'string' }, heading: { type: 'string' }, pages: { type: 'string' } } } };
const typesSchema = outputParser({
  type: '@n8n/n8n-nodes-langchain.outputParserStructured',
  version: 1.3,
  config: {
    name: 'Types schema',
    parameters: {
      schemaType: 'manual',
      autoFix: false,
      inputSchema: JSON.stringify({
        type: 'object',
        properties: {
          files: { type: 'array', items: { type: 'object', properties: {
            file: { type: 'string' },
            type: { type: 'string', enum: ['CPS', 'RC', 'AVIS', 'BPDE', 'AE_DSH', 'ANNEXE', 'AUTRE'] },
            contains: { type: 'array', items: { type: 'string', enum: ['CPS', 'RC', 'AVIS', 'BPDE', 'AE_DSH', 'ANNEXE'] } }
          }, required: ['file', 'type'] } },
          map: { type: 'object', properties: { bpu: place, lots: place, specs: place } }
        },
        required: ['files', 'map']
      })
    }
  }
});

// One LLM call per AO: types every file and maps where the BPU, lots and specs are.
const classify = node({
  type: '@n8n/n8n-nodes-langchain.chainLlm',
  version: 1.9,
  config: {
    name: 'Classify',
    executeOnce: true,
    retryOnFail: true,
    maxTries: 2,
    waitBetweenTries: 5000,
    onError: 'continueErrorOutput',
    parameters: { promptType: 'define', text: expr('{{ $json.prompt }}'), hasOutputParser: true },
    subnodes: { model: gemini, outputParser: typesSchema }
  }
});

const typed = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Typed', onError: 'continueErrorOutput', parameters: { jsCode: CODE_TYPED } }
});

const save = node({
  type: 'n8n-nodes-base.postgres',
  version: 2.6,
  config: {
    name: 'Save',
    executeOnce: true,
    onError: 'continueErrorOutput',
    parameters: {
      operation: 'executeQuery',
      query: "with r as (\n  select * from jsonb_to_recordset($2::jsonb) as r(ao_key text, ref text, org text, document_index int, file_name text, markdown text, error text, main_type text, doc_types jsonb)),\nins as (\n  insert into public.ao_texts (ao_key, ref, org, document_index, file_name, doc_types, main_type, markdown, parser, error, type_source)\n  select ao_key, ref, org, document_index, file_name, array(select jsonb_array_elements_text(doc_types)), main_type,\n         coalesce(markdown, ''), 'idp', error, 'llm' from r\n  on conflict (ao_key, document_index) do update set file_name = excluded.file_name, doc_types = excluded.doc_types,\n    main_type = excluded.main_type, markdown = excluded.markdown, parser = excluded.parser, error = excluded.error,\n    type_source = excluded.type_source, created_at = now()\n  returning document_index),\ndel as (delete from public.ao_texts t where t.ao_key = $1 and t.document_index not in (select document_index from r))\nselect count(*)::int as saved from ins;",
      options: { queryReplacement: expr("{{ [ $json.rows[0].ao_key, JSON.stringify($json.rows.map(r => ({ ao_key: r.ao_key, ref: r.ref, org: r.org, document_index: r.document_index, file_name: r.file_name, markdown: r.markdown, error: r.error, main_type: r.main_type, doc_types: r.doc_types }))) ] }}") }
    },
    credentials: INDEX
  }
});

// The AO's earlier vectors go before the new ones are inserted (a re-read replaces, never duplicates).
const clearVectors = node({
  type: 'n8n-nodes-base.postgres',
  version: 2.6,
  config: {
    name: 'Clear vectors',
    executeOnce: true,
    onError: 'continueErrorOutput',
    parameters: {
      operation: 'executeQuery',
      query: "with d as (delete from public.ao_chunks_vs where metadata->>'ao_key' = $1 returning 1) select count(*)::int as removed from d;",
      options: { queryReplacement: expr("{{ [ $('Typed').first().json.rows[0].ao_key ] }}") }
    },
    credentials: INDEX
  }
});

const chunkItems = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Chunk items', onError: 'continueErrorOutput', parameters: { jsCode: CODE_CHUNK_ITEMS } }
});

const qwen = embeddings({
  type: '@n8n/n8n-nodes-langchain.embeddingsOpenAi',
  version: 1.2,
  config: {
    name: 'Qwen text-embedding-v4',
    parameters: { model: 'text-embedding-v4', options: { dimensions: expr('{{ 768 }}'), batchSize: 10, stripNewLines: false } },
    credentials: { openAiApi: newCredential('Qwen embeddings') }
  }
});

// The IDP's chunks are already sized for embedding: this splitter only cuts a chunk above 6,000 characters.
const keepChunks = textSplitter({
  type: '@n8n/n8n-nodes-langchain.textSplitterRecursiveCharacterTextSplitter',
  version: 1,
  config: { name: 'Keep chunks', parameters: { chunkSize: 6000, chunkOverlap: 0 } }
});

const chunkLoader = documentLoader({
  type: '@n8n/n8n-nodes-langchain.documentDefaultDataLoader',
  version: 1.1,
  config: {
    name: 'Chunk loader',
    parameters: {
      dataType: 'json',
      jsonMode: 'expressionData',
      jsonData: expr('{{ $json.text }}'),
      textSplittingMode: 'custom',
      options: { metadata: { metadataValues: [
        { name: 'ao_key', value: expr('{{ $json.ao_key }}') },
        { name: 'ref', value: expr('{{ $json.ref }}') },
        { name: 'org', value: expr('{{ $json.org }}') },
        { name: 'file', value: expr('{{ $json.file }}') },
        { name: 'type', value: expr('{{ $json.type }}') },
        { name: 'pages', value: expr('{{ $json.pages }}') },
        { name: 'heading', value: expr('{{ $json.heading }}') },
        { name: 'chunk_type', value: expr('{{ $json.chunk_type }}') }
      ] } }
    },
    subnodes: { textSplitter: keepChunks }
  }
});

const vectors = node({
  type: '@n8n/n8n-nodes-langchain.vectorStorePGVector',
  version: 1.4,
  config: {
    name: 'Vector store',
    onError: 'continueErrorOutput',
    parameters: { mode: 'insert', tableName: 'ao_chunks_vs', embeddingBatchSize: 200, options: { skipInitializationCheck: true } },
    credentials: INDEX,
    subnodes: { embedding: qwen, documentLoader: chunkLoader }
  }
});

const result = node({
  type: 'n8n-nodes-base.code',
  version: 2,
  config: { name: 'Result', executeOnce: true, parameters: { jsCode: CODE_RESULT } }
});

const finish = node({
  type: 'n8n-nodes-base.postgres',
  version: 2.6,
  config: {
    name: 'Finish',
    parameters: {
      operation: 'executeQuery',
      query: "select public.manifest_save($1, $2, null, $3::jsonb) as saved, public.stage_finish('text', $1, $2, $4, $5::boolean, nullif($6, ''), $7::jsonb) as stage;",
      options: { queryReplacement: expr('{{ [ $json.ref, $json.org, JSON.stringify($json.manifest), $json.holder, String($json.ok), $json.error, JSON.stringify($json.result) ] }}') }
    },
    credentials: HELPER
  }
});

const fail = node({
  type: 'n8n-nodes-base.postgres',
  version: 2.6,
  config: {
    name: 'Fail',
    executeOnce: true,
    parameters: {
      operation: 'executeQuery',
      query: "select public.stage_finish('text', $1, $2, $3, false, $4, '{}'::jsonb) as stage;",
      options: { queryReplacement: expr("{{ (() => { const j = $('Claim').first().json.job; const e = $json.error; const m = e ? String(e.message || e.description || e) : 'erreur inconnue'; return [ j.ref_consultation, j.org_acronyme, j.holder, ($prevNode.name + ' : ' + m).slice(0, 900) ]; })() }}") }
    },
    credentials: HELPER
  }
});

export default workflow('ao-read-v2', 'AO · Read v2 (step text)')
  .add(push).to(claim).to(claimed.onTrue(ao))
  .add(ao).to(zip)
  .add(zip).to(idp)
  .add(idp).to(parsed.onTrue(docs).onFalse(wait15))
  .add(wait15).to(poll)
  .add(poll).to(parsed)
  .add(docs).to(classify)
  .add(classify).to(typed)
  .add(typed).to(save)
  .add(save).to(clearVectors)
  .add(clearVectors).to(chunkItems)
  .add(chunkItems).to(vectors)
  .add(vectors).to(result)
  .add(result).to(finish)
  .add(ao.onError(fail))
  .add(zip.onError(fail))
  .add(idp.onError(fail))
  .add(poll.onError(fail))
  .add(docs.onError(fail))
  .add(classify.onError(fail))
  .add(typed.onError(fail))
  .add(save.onError(fail))
  .add(clearVectors.onError(fail))
  .add(chunkItems.onError(fail))
  .add(vectors.onError(fail));
