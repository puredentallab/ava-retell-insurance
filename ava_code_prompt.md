# Ava Code prompt: Retell insurance voice agent v1

Paste everything below the line into an Ava Code session. Put `retell_insurance_setup.py` and `insurance_agent_prompt.md` on Ava first (same directory).

---

Task: stand up the Pure Dental insurance voice agent v1 on our existing Retell account, and wire its post-call output into the existing voice-hooks service. Read session-notes.md first for platform state.

Decisions already made (do not reopen):
- v1 scope is general insurance Q&A from the knowledge base plus message-taking. No patient lookup, no Denticon calls, no phone number attached. Test by web call only.
- Post-call sink is the existing voice-hooks service (port 8440) and the existing call-log pipeline. Do NOT create a new service, container, or store.
- Retell stays isolated: no live call path into Ava. Post-call handling is async.
- The Retell model must not be a Claude model (the setup script enforces this).
- Honest-absence: a missing field is stored as missing, never as a zero or a "no".

Inputs I am providing:
- `retell_insurance_setup.py` and `insurance_agent_prompt.md` (already on Ava; tell me if you can't find them and stop).
- The knowledge base is created by the script, not in the dashboard, because it needs non-default chunk settings (max 6000 / min 2000, immutable after creation) so the whole plan list stays in one chunk. See step 1e.
- The Retell API key is already on Ava wherever the existing Retell integration keeps it. Find it, use it from the environment, and never print it or write it into a new file.

Step 1 - inspect, change nothing, and report back before going further:
a. How voice-hooks receives Retell webhooks today: route path(s), the public URL they are reachable at through the cloudflared tunnel (both the with-prefix and without-prefix route definitions), which events it handles, and whether it verifies `X-Retell-Signature`.
b. How voice-hooks decides what to do with an event: is there any per-agent routing on `call.agent_id`, or does every Retell call go down one path?
c. What a call-log row needs (the 20-column sheet contract) and which service is the single writer to it.
d. Run `python3 retell_insurance_setup.py preflight` and paste the output (agents, voice IDs, KB status).
e. Run `python3 retell_insurance_setup.py create-kb` once and paste the output. This is the only write in step 1. Confirm the response shows max_chunk_size 6000, min_chunk_size 2000 and auto-refresh true. If Retell refuses to create a knowledge base with no sources, stop and tell me; do not add placeholder text. I will then add the Google Doc ("Participating Insurance Plans") to that knowledge base in the Retell dashboard and tell you when it is done; set `RETELL_KB_ID` to the id from this step.
Stop here and give me this report plus your proposed change for step 3. Wait for my go.

Step 2 - create the agent (after my go):
- Set `RETELL_VOICE_ID` to the voice I pick from the preflight list, and `RETELL_WEBHOOK_URL` to the existing public voice-hooks Retell webhook URL from step 1a.
- Run `python3 retell_insurance_setup.py create`.
- The request bodies were written from Retell's API docs but not run against the live API. If Retell rejects a field (most likely candidates: `model` / `model_temperature`, which the docs mark deprecated in favor of `model_config`, and the shape of `post_call_analysis_data`), check https://docs.retellai.com/api-references/create-retell-llm and create-agent, make the minimal fix in the script, and tell me exactly what you changed. Do not drop a field silently to get a 201.
- If the LLM was created but the agent create failed, the LLM id is already in `retell_insurance_state.json`; fix and finish the agent rather than creating a second LLM.

Step 3 - voice-hooks handling for this agent (smallest change that works):
- On `call_analyzed` for this agent_id, take `call.call_analysis.custom_analysis_data` (fields: message_taken, message_for, caller_name, callback_number, callback_preference, office, carrier, employer_or_union, group_number, card_provider_phone, insurance_question, answered_from_knowledge_base) plus call_id, timestamps, and the transcript, and hand it to the existing call-log pipeline through its existing writer. Confirm the actual payload path from a real event rather than trusting this description.
- Signature verification must be on for this path: HMAC-SHA256 over raw body + timestamp, header `X-Retell-Signature` in the form `v=<ms>,d=<hex>`, keyed with the webhook-badged API key, reject if older than 5 minutes. Use the Retell SDK's `verify` helper if the SDK is already a dependency.
- Dedupe on event + call_id (Retell retries up to 3 times on non-2xx; respond within 10 seconds and do the work async).
- `message_taken == true` rows should surface as needing a callback; `message_taken == false` rows are logged only. Missing caller_name or callback_number stays empty and is flagged, not guessed from the transcript.
- Message delivery: the insurance manager wants taken messages to reach the insurance team at insurance@puredental.com by email or by Google Chat. In step 1, report which outbound mechanisms voice-hooks already has (the existing Chat alert path, any mail-sending path) and propose the one that needs the least new code. Do not add a new mail dependency without my go. `message_for == treatment_coordinator` messages must be labeled as such so the insurance team can forward them; do not invent a second destination.
- Volume: the insurance manager will decide between message-taking and live transfer based on how many callers reach the message step. Make sure the call-log data lets me count, per day, total calls for this agent, calls with message_taken true, and the split by message_for. No dashboard; a query I can run is enough.
- No LLM enrichment of these calls on Ava in v1.

Step 4 - verify against the machine, not from memory:
- `python3 retell_insurance_setup.py show` and paste the output. `prompt_matches_local_file` must be true, the KB id must be attached, the model must be non-Claude, and the webhook URL must be the voice-hooks URL.
- After I place a test web call from the Retell dashboard, show me: the voice-hooks log line for that call_id, the signature check result, and the resulting call-log row. If the row is not there, say so; do not report done.
- Retrieval check: I will open the "Knowledge Base Retrieval" link on a test call turn in Retell's call history. The retrieved context must contain the office heading ("Manorville and Wading River" or "New Jersey") along with the plan lines. If the list arrives split without its heading, the single-chunk setup did not hold and we stop and rethink before any further testing.
- Replay the same webhook body once and show that it does not create a second row.

Report format: what you found, what you changed (files and diffs), verification output, and anything you could not verify.
