"""Voice interview server: one WebRTC connection runs one Pipecat pipeline."""

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from loguru import logger
from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import EndFrame, LLMRunFrame
from pipecat.observers.user_bot_latency_observer import UserBotLatencyObserver
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.connection import IceServer, SmallWebRTCConnection
from pipecat.transports.smallwebrtc.request_handler import (
    SmallWebRTCPatchRequest,
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.turns.user_stop import TurnAnalyzerUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner
from pydantic import BaseModel, StringConstraints

from config import load_config
from prompts import CLOSING_INSTRUCTION, OPENING_INSTRUCTION, build_system_prompt
from services import create_llm, create_stt, create_tts, llm_problem, preload

cfg = load_config()
logger.remove()
logger.add(sys.stderr, level=cfg.log_level)


class Interview(BaseModel):
    """What the candidate chose on the form."""

    role: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\r\n]+$")
    ]
    level: Literal["Fresher", "Mid", "Senior"]
    type: Literal["Technical", "HR", "Behavioral"]


class Offer(BaseModel):
    """The browser client's WebRTC offer, with the form values in requestData."""

    sdp: str
    type: str
    pc_id: str | None = None
    restart_pc: bool | None = None
    requestData: Interview


def log_latency(observer: UserBotLatencyObserver) -> None:
    turn = 0

    @observer.event_handler("on_latency_breakdown")
    async def on_latency_breakdown(_, breakdown):
        nonlocal turn
        turn += 1
        total = sum(part.duration_secs for part in breakdown.contributions)
        lines = "\n".join(f"    {line}" for line in breakdown.turn_contribution_lines())
        logger.info(f"Turn {turn}: time to first audio {total:.2f}s\n{lines}")


async def run_interview(connection: SmallWebRTCConnection, interview: Interview) -> None:
    transport = SmallWebRTCTransport(
        webrtc_connection=connection,
        params=TransportParams(audio_in_enabled=True, audio_out_enabled=True),
    )
    llm = create_llm(
        cfg, build_system_prompt(interview.role, interview.level, interview.type, cfg.max_questions)
    )
    context = LLMContext()
    user_turns, assistant_turns = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            # Silero hears speech start and stop. The Smart Turn model then decides whether
            # the candidate has finished or is only pausing. Speech during a reply
            # interrupts the interviewer (Pipecat's default start strategies).
            vad_analyzer=SileroVADAnalyzer(params=VADParams(stop_secs=cfg.vad_stop_secs)),
            user_turn_strategies=UserTurnStrategies(
                stop=[
                    TurnAnalyzerUserTurnStopStrategy(
                        turn_analyzer=LocalSmartTurnAnalyzerV3(
                            params=SmartTurnParams(stop_secs=cfg.turn_max_silence_secs)
                        )
                    )
                ]
            ),
        ),
    )

    # Each stage streams into the next, and the TTS starts at the first full sentence.
    pipeline = Pipeline(
        [
            transport.input(),
            create_stt(cfg),
            user_turns,
            llm,
            create_tts(cfg),
            transport.output(),
            assistant_turns,
        ]
    )
    latency = UserBotLatencyObserver()
    log_latency(latency)
    worker = PipelineWorker(
        pipeline, params=PipelineParams(enable_metrics=True), observers=[latency]
    )

    @worker.rtvi.event_handler("on_client_ready")
    async def on_client_ready(_):
        context.add_message({"role": "developer", "content": OPENING_INSTRUCTION})
        await worker.queue_frame(LLMRunFrame())

    # Small models lose count, so the question limit is kept here and not left to the LLM.
    # The opening turn holds question one, and each later turn asks the next.
    questions = 0

    @assistant_turns.event_handler("on_assistant_turn_stopped")
    async def on_assistant_turn_stopped(_, message):
        nonlocal questions
        if not message.content:
            return
        if questions >= cfg.max_questions:
            # This was the goodbye. If the candidate cut it short, let the next one finish.
            if not message.interrupted:
                await worker.queue_frame(EndFrame())
            return
        questions += 1
        if questions == cfg.max_questions:
            context.add_message({"role": "developer", "content": CLOSING_INSTRUCTION})

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(*_):
        await worker.cancel()

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    await runner.run()


webrtc = SmallWebRTCRequestHandler(ice_servers=[IceServer(**s) for s in cfg.ice_servers])
sessions: dict[str, asyncio.Task] = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    global cfg
    cfg = await preload(cfg)
    logger.info(f"Ready. Open http://localhost:{cfg.port}")
    yield
    await webrtc.close()
    await asyncio.gather(*sessions.values(), return_exceptions=True)


app = FastAPI(title="Voice interview", lifespan=lifespan)


@app.get("/api/status")
async def status():
    """What the page needs before a call: any LLM problem, and how to reach this server."""
    problem = await llm_problem(cfg)
    return {"ready": problem is None, "problem": problem, "iceServers": cfg.ice_servers}


@app.post("/api/offer")
async def offer(body: Offer):
    # A known pc_id is a reconnection. An unknown one belongs to an interview that is over.
    if body.pc_id and body.pc_id not in sessions:
        raise HTTPException(404, "This interview has ended")

    async def start(connection: SmallWebRTCConnection):
        task = asyncio.create_task(run_interview(connection, body.requestData))
        sessions[connection.pc_id] = task

        def finished(done: asyncio.Task):
            sessions.pop(connection.pc_id, None)
            if not done.cancelled() and (error := done.exception()):
                logger.opt(exception=error).error("Interview stopped by an error")
                asyncio.create_task(connection.disconnect())

        task.add_done_callback(finished)

    return await webrtc.handle_web_request(
        SmallWebRTCRequest(
            sdp=body.sdp, type=body.type, pc_id=body.pc_id, restart_pc=body.restart_pc
        ),
        start,
    )


@app.patch("/api/offer")
async def ice_candidate(body: SmallWebRTCPatchRequest):
    await webrtc.handle_patch_request(body)
    return {"status": "success"}


app.mount("/", StaticFiles(directory=Path(__file__).parent.parent / "web", html=True))

if __name__ == "__main__":
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="warning")
