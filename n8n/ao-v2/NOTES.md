# AO · Analyse v2 — build notes (tatifar)

Project: `g9eAgGpkvg3IlMqR` (personal project of the tatifar847 instance).
User preferences: none saved (checked 2026-11-30).

## Credentials (ids only)
- DeepSeek: `az2K0K1qiPKu2l0G` (deepSeekApi) — model `deepseek/deepseek-flash`
- doc-intel API: `x2aBmpF8bzE0UtfS` (httpBearerAuth) — created by the owner

## v1 (unchanged, reference only)
- Workflow `AO · Agent · Test` `ulXMC0mZKYWALbT1` (form path `ao-agent-test`)
- Agents `AO · Analyste` `vRTDWruVGnzIkCsK`, `AO · Lots` `KDbHetRobxrHjssv`
- Tables: AO Pages `02KNaQSapEeV0FTt`, AO Lots `k2C9uOXUIUtjTR0j`,
  AO BPU Lines `Zb2dy5vYShcNqTGs`, AO Results `DrTHcu0A4QJ4wl2Y`
- `schemas/analyste.json`, `v1-assembler.js`, `v1-catalogue.js` copied from v1 version
  `a2fdf6c6-a064-428a-96cc-f3b89b062679`.

## v2 artifacts
- Agent `AO · Analyste v2` `mJKsQYpsk6Rbw5IH` (draft, valid; answers in plain JSON text since run 686)
- Agent `AO · Lots v2` `2rJGbYXAwyzapxdC` (draft, valid)
- Agent `AO · BPU v2` `5evdb9vA1FKHD5C9` (draft, valid)
- Workflow `AO · Analyse v2` `RQDHuBh77OvqwPNl` (not published; form path `ao-analyse`)
  https://tatifar847.app.n8n.cloud/workflow/RQDHuBh77OvqwPNl
  Built from `dist/workflow.js` (`node n8n/ao-v2/build.mjs`). Saved in steps: skeleton via
  create_workflow_from_code, then Router/Assembler/Erreur code and the three output schemas
  via update_workflow (setNodeParameter). The saved copy matches `dist/workflow.js` except
  that the Router's `[\u0300-\u036f]` escape is stored as the literal combining characters
  (same regex range).
- Instance URL: https://tatifar847.app.n8n.cloud

## Model switch (2026-11-30, owner's request)
- All three agents moved from DeepSeek to Google `gemini-3.5-flash-lite` (credential
  `Google Gemini(PaLM) Api account` `5bEeYbNaoZQR47jH`). Gemini rejects the Lots/BPU output
  schemas ("too many states for serving", run 688), so all three agents answer in JSON text.
- Synthetic run 689 (Gemini): 73.8k in / 11.5k out ≈ $0.051, 48 s; DeepSeek run 687:
  53.1k in / 14.4k out ≈ $0.017, 78 s. Gemini Analyste called workspace tools (ls, find,
  write file) before answering — 58k of its input tokens.

- Owner then chose `gemini-3.8-flash` ($0.75 / $3.75 per 1M) for all three agents. Prompts
  now say "no tools" (Flash Lite wandered through workspace tools) and BPU gives bare lot
  numbers. Budget guardrails kept: $0.15 per session, $10 per month per agent.

- Gemini 3.8 Flash and 3.6 Flash then failed with Google "model is currently experiencing
  high demand" (3 retries over ~3 min, runs 690/691). Owner chose to fall back to
  `gemini-3.5-flash-lite` for now. Run 693 (Flash Lite, no-tools prompts): 56.4k in /
  12.3k out ≈ $0.048, 49 s; 4 risks, 4 lots, 13 BPU lines. The Analyste still calls the
  runtime's built-in tools (get_environment, workspace write/read) despite the prompt.

## Model facts (discover_agent_assets, 2026-11-30)
- `deepseek-flash` = DeepSeek V4.1 Flash: context 1,048,576 tokens, output 393,216;
  cost per 1M tokens: input $0.15, output $0.60, cache read $0.003.
- So `ANALYSTE_MAX_TOKENS=110000` is a cost/quality guard, not a context limit (kept).
- Rough cost for q9t_995330 (183k tokens): Analyste ~$0.02, Lots 6 batches ~$0.05,
  BPU ~$0.01 → ~$0.09. Router puts the parts shared by all Lots batches (lot table)
  first in each message so DeepSeek's prefix cache can apply.
