# Mock interview: live voice, fully local

One page where you talk to an AI interviewer. Speech recognition, the language model and the voice all run on your machine. There are no accounts, API keys or stored data.

```
Browser mic ──WebRTC──> Silero VAD + Smart Turn ──> faster-whisper ──> Ollama ──> Kokoro ──WebRTC──> Browser
```

Built on Pipecat 1.19.0, which is pinned because its API changes often.

## Prerequisites

| | |
|---|---|
| Python | **3.11 or 3.12** recommended. Pipecat 1.19 doesn't support 3.10. |
| Ollama | From https://ollama.com/download |
| Browser | A current Chrome, Edge, Firefox or Safari |
| Disk | About 7 GB for the default models |
| GPU (optional) | NVIDIA with CUDA 12 and cuDNN 9, for Whisper. Ollama finds the GPU by itself. |
| macOS | 14 or later on Apple silicon. Whisper runs on the CPU there. |
| ffmpeg | Not needed. The Python packages include their own audio decoder. |

You don't need Node.js. The browser client is already bundled in `web/vendor`.

## Install

Get the language model:

```bash
ollama pull llama3.1:8b
```

Linux or macOS:

```bash
cd server
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Windows (PowerShell):

```powershell
cd server
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

### NVIDIA GPU for Whisper

On Linux, install the libraries with pip and set the path **in the same terminal, before starting the server**:

```bash
pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
export LD_LIBRARY_PATH=$(python -c 'import os, nvidia.cublas.lib as b, nvidia.cudnn.lib as d; print(os.path.dirname(b.__file__) + ":" + os.path.dirname(d.__file__))')
```

On Windows, install CUDA 12 and cuDNN 9 from NVIDIA and make sure that their DLL folders are on `PATH`. See the GPU section of the [faster-whisper README](https://github.com/SYSTRAN/faster-whisper#gpu).

## Run

If Ollama isn't already running, start it with `ollama serve` in another terminal. Then:

```bash
cd server
source .venv/bin/activate      # Windows: .venv\Scripts\Activate.ps1
python main.py
```

Wait for `Ready`, then open **http://localhost:7860**. The first start downloads Whisper and Kokoro, so it takes a few minutes. After that, everything works offline.

## Change the models

Edit `server/.env` and restart. `.env.example` explains every setting.

| | Setting | Examples |
|---|---|---|
| Speech to text | `STT_MODEL` | `distil-large-v3` (GPU default), `small.en` (CPU default), `base.en`, `large-v3` |
| | `STT_DEVICE` | `auto`, `cuda`, `cpu` |
| Language model | `LLM_MODEL` | `llama3.1:8b`, `qwen2.5:7b`. Run `ollama pull` first. |
| Text to speech | `TTS_PROVIDER` | `kokoro`, `piper` |
| | `KOKORO_VOICE` | `af_heart`, `am_michael`, `bf_emma`, `bm_george` |
| | `PIPER_VOICE` | `en_US-ryan-medium`, `en_US-lessac-medium` |

If Kokoro can't load, the server switches to Piper. If Whisper reports an error on the GPU, it switches to `small.en` on the CPU. The console says when either happens.

**A different engine:** each model comes from one function in `server/services.py`: `create_stt`, `create_llm` and `create_tts`. Return any other Pipecat service from it. `main.py` doesn't change.

**The interviewer:** edit `server/prompts.py`. Set the number of questions with `MAX_QUESTIONS`. The server counts them, because small models lose track.

## CPU only

Pull a smaller model with `ollama pull llama3.2:3b`, then set this in `server/.env`:

```ini
STT_DEVICE=cpu
STT_MODEL=base.en
STT_COMPUTE_TYPE=int8
LLM_MODEL=llama3.2:3b
LLM_MAX_TOKENS=120
TTS_PROVIDER=piper
```

It works, but expect several seconds of delay per turn. If accents or technical terms are misheard, try `STT_MODEL=small.en`.

## Latency

The console reports every turn, from the moment you stop talking to the first audio:

```
Turn 3: time to first audio 2.33s
     0.500s  endpointing wait     [config: VAD stop_secs]
     ...     transcription, LLM inference, sentence aggregation, speech synthesis
```

Turn 1 is timed from the connection instead. Work on the largest line first:

- **endpointing wait:** lower `VAD_STOP_SECS` to 0.3 or 0.2. Replies come sooner, but the interviewer is more likely to answer during a pause.
- **transcription:** check that the startup log says `on cuda`. Use a smaller `STT_MODEL`.
- **LLM inference:** `ollama ps` should show `100% GPU`. Start Ollama with `OLLAMA_KEEP_ALIVE=1h`, so that it doesn't unload the model between interviews.
- **speech synthesis:** Kokoro uses the CPU by default. To try the GPU, run `pip uninstall onnxruntime`, then `pip install onnxruntime-gpu`. Piper is faster and sounds less natural.

## Troubleshooting

**The browser never asks for the microphone.** Browsers only allow it on `http://localhost`, `http://127.0.0.1` or HTTPS. Opening `http://192.168.x.x:7860` won't work without HTTPS.

**"No microphone access".** Click the icon beside the address, allow the microphone and reload. Also check the microphone permission for your browser in the system settings.

**Using another device.** Run `ngrok http 7860 --basic-auth 'name:password'` and open the HTTPS address it shows. ngrok carries the page but not the audio, which travels over UDP straight between the two computers. The same Wi-Fi works as is. For another network, set `ICE_SERVERS=stun:stun.l.google.com:19302`. Strict networks (many mobile and office ones) also need a TURN server, added to `ICE_SERVERS` with `TURN_USERNAME` and `TURN_PASSWORD`.

**"Can't reach Ollama" or "The model isn't installed".** Run the command in the message, then press Start again.

**A model download fails.** Whisper and Piper come from huggingface.co, and Kokoro comes from github.com. Check that your network allows both, then restart. Whisper is stored in `~/.cache/huggingface`, and the voices in `~/.cache/pipecat`.

**`libcublas` or `libcudnn` not found, or the server exits while loading Whisper.** The CUDA libraries are missing or not on the path. Follow the GPU steps above, or set `STT_DEVICE=cpu`.

**The interviewer interrupts itself.** Its voice is reaching your microphone. Use headphones or lower the volume.

**It answers before you finish.** Raise `VAD_STOP_SECS` to 0.8. If it waits too long after unfinished-sounding answers, lower `TURN_MAX_SILENCE_SECS`.

**It forgets the start of a long interview.** Start Ollama with `OLLAMA_CONTEXT_LENGTH=8192`.

**Harmless warnings.** `No screen video transceiver is available`, `Timeout: No audio frame received` and `VAD stop_secs differs from the recommended default` don't need any action.

## Privacy

Nothing is written to disk. The transcript lives in the browser page and in the server's memory during the call. With `LOG_LEVEL=DEBUG`, transcripts and prompts are printed to the console.

## Files

```
server/main.py        Pipeline, WebRTC endpoints, question limit, latency log
server/services.py    Model factories, preloading, fallbacks
server/prompts.py     What the interviewer is told
server/config.py      Reads .env
web/                  The page: index.html, style.css, app.js
web/vendor/           Bundled Pipecat browser client
web/vendor-src/       Rebuilds the bundle (npm install && npm run build). Only for updates.
```

Piper is licensed under GPL-3.0. Keep that in mind if you distribute this with Piper included.
