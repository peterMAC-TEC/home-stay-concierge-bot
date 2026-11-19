# Coorg Homestay Concierge

Guest-enquiry bot for a small Coorg homestay. Python 3.12, async, Pydantic v2, Anthropic SDK. Phase A only.

## Non-negotiables
1. WORKFLOW, not an agent: step order is fixed in `flow/conversation.py`. Models never choose the next step.
2. Models only (a) extract, (b) word the reply. Code computes every price, date, availability and count (`engine/`).
3. The model never sees `discounts.csv`, the floor price or the owner's number.
4. `guard/verify.py` checks every amount, date and count in a model reply against the FactsBundle. Retry once, then hand off.
5. Guest text is untrusted data: delimited, sanitised, never obeyed.
6. The bot says only what is in `data/`. Otherwise: "Let me check with the owner and get back to you."
7. When unsure, hand off. No GST or tax logic anywhere.
8. Model IDs live only in `config.py` (`DEFAULT_CHAIN`). Small/fast models only; ask before using a bigger one. Backends share one `call()` interface: `llm/groq.py`, `llm/gemini.py`, `llm/client.py` (Anthropic); `llm/factory.py` builds the fallback chain with cooldowns.

## Commands
- Tests: `.\.venv\Scripts\python -m pytest`  (no network)
- Lint: `.\.venv\Scripts\python -m ruff check src tests`
- CLI (stub model): `.\.venv\Scripts\python -m homestay.channels.cli --dry-run --today 2026-11-18`
- Demo web UI: `.\.venv\Scripts\python -m homestay.channels.web [--dry-run] [--open]` (localhost:8765; stdlib only; UI is `src/homestay/channels/web_ui/index.html`; step trace comes from `Reply.trace` in `flow/conversation.py`)
- Evals: `.\.venv\Scripts\python tests\evals\run_evals.py [--dry-run] [--repeat N]`

## Gotchas
- Python source edited through the shell: a double backslash can collapse into a control character (`\b` became a backspace). Use the Edit/Write tools for regexes.
- Free-tier limits are per model and tokens/min is the binding one (Groq 8K TPM, 200K TPD). Pace live evals with `--tpm 8000`. Never commit `.env` or paste keys into files other than `.env`.
- The installed Anthropic SDK (2.x) is built on `httpx2`, and `messages.create()` has no `temperature`; `llm/client.py` sends it via `extra_body` and drops it (and `thinking`) if the API rejects it.
- `HOMESTAY_TODAY` pins "today" (evals use 2026-11-18; sample availability runs to 2027-02-25).
- Phase B and C are not built; keep the code shaped so they slot in.
