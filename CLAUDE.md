# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

A spoken mock interview that runs entirely locally: a FastAPI + Pipecat server (`server/`) and a plain-JS page (`web/`). No accounts, API keys or stored data; transcripts are never written to disk.

## Commands

```bash
./start-mac.sh                                # Apple silicon: set up everything, start the server, open the browser

cd server && .venv/bin/python main.py         # Start only the server (Ollama must be running), http://localhost:7860
LOG_LEVEL=DEBUG .venv/bin/python main.py      # Also print transcripts and prompts

curl -s localhost:7860/api/status             # Is the server up, and can it use the LLM?

cd web/vendor-src && npm install && npm run build   # Rebuild web/vendor/pipecat-client.js (only to update the client)
```

- There are no tests and no linter. Checking a change means running the server and holding a call in a browser; the console logs a per-turn latency breakdown.
- The server doesn't auto-reload: restart it after changing Python or `.env`. For changes in `web/`, reload the page; there is no build step.
- Python must be 3.11 or later. The first start downloads the Whisper and Kokoro models.
- `server/.python/` and `server/python-mac.tar.gz` are a private Python that `start-mac.sh` downloads, not project code. Exclude them, along with `.venv/`, from searches.

## Architecture

```
mic ─WebRTC─> Silero VAD + Smart Turn ─> faster-whisper ─> Ollama ─> Kokoro/Piper ─WebRTC─> browser
```

**One connection, one pipeline.** `POST /api/offer` carries the WebRTC offer, with the form values in `requestData`. Each new connection starts a `run_interview` task in `main.py` that builds its own pipeline, tracked in `sessions` by `pc_id`. An offer with a known `pc_id` is a reconnection; an unknown one gets a 404 because that interview is over.

**Models are shared across interviews.** Pipecat's stock services reload the model for each connection. `services.py` avoids this with `lru_cache`: a `WhisperSTTService` subclass overrides `_load`, and the `Kokoro` class is monkeypatched. It also puts an empty `mlx_whisper` module in `sys.modules` on Apple silicon, which must happen before the Whisper import.

**Startup can change the config.** `Config` is frozen. `preload()` runs every model once and returns a new config with any fallback applied (Whisper on GPU to `small.en` on CPU, Kokoro to Piper), and `lifespan` replaces the global `cfg` with it. An Ollama problem is only a warning at startup; `/api/status` reports it to the page before each call.

**The server counts the questions, not the LLM.** In `run_interview`, each non-empty assistant turn counts as one question. At `MAX_QUESTIONS`, `CLOSING_INSTRUCTION` is added to the context, so the next reply is the goodbye. An `EndFrame` then ends the call, unless the goodbye was interrupted, in which case the next one gets to finish. The system prompt tells the model not to say goodbye before then, so keep the two consistent.

**The page is driven by RTVI events.** `app.js` sets `data-view` (setup/call/done) and `data-state` on `<body>`, and the CSS shows and hides things from those. Interviewer transcript lines are made of segments keyed by `segment_id`, each marked as spoken or not, so that an interruption can mark the cut sentence and drop the ones never said.

## Conventions and constraints

- `pipecat-ai` is pinned to 1.19.0 because its API changes often, and `services.py` relies on its internals. Check the installed source in `server/.venv` rather than assuming an API. Upgrading means rechecking the overrides above.
- To swap a model, change only its `create_*` function in `services.py`; `main.py` shouldn't need to know which engine is used.
- A new setting goes in the `Config` dataclass, `load_config()` and `.env.example`. An empty value in `.env` means the default.
- The levels and interview types are repeated in the `Interview` model (`main.py`), the guide dictionaries (`prompts.py`) and the radio buttons (`index.html`). Change all three together.
- LLM replies are read aloud, so prompts must keep asking for short, plain sentences without markdown.
- `web/vendor/pipecat-client.js` is generated; don't edit it by hand. The bundle replaces `daily-js` with a stub, so `app.js` must use `WavMediaManager`.
- Browsers allow the microphone only on localhost or HTTPS.
