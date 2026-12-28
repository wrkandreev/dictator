"""Entry point executed by the managed Python interpreter."""

import argparse
import json
import wave
from pathlib import Path

if __package__:
    from .glossary import GlossaryFormatError, GlossaryMatcher, parse_glossary
else:
    from glossary import GlossaryFormatError, GlossaryMatcher, parse_glossary


SAMPLE_RATE = 16_000
BLOCK_FRAMES = SAMPLE_RATE * 300


def load_models(model_dir: Path):
    import onnx_asr
    import onnxruntime as ort

    asr = onnx_asr.load_model(
        "gigaam-v3-e2e-rnnt",
        path=model_dir / "gigaam",
        quantization="int8",
        providers=["CPUExecutionProvider"],
    )
    vad_options = ort.SessionOptions()
    vad_options.intra_op_num_threads = 1
    vad = onnx_asr.load_vad(
        "silero-vad",
        path=model_dir / "silero",
        providers=["CPUExecutionProvider"],
        sess_options=vad_options,
    )
    return asr.with_vad(vad, max_speech_duration_s=20)


def timestamp(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def transcribe(model, audio_path: Path, transcript_path: Path, glossary: GlossaryMatcher | None = None) -> None:
    import numpy as np

    use_confidence = glossary is not None and glossary.uses_token_confidence
    if use_confidence:
        model = model.with_timestamps()
    with (
        wave.open(str(audio_path), "rb") as audio,
        transcript_path.open("w", encoding="utf-8-sig", newline="\r\n") as transcript,
    ):
        total_frames = audio.getnframes()
        last_percent = 0
        frames_read = audio.tell()
        while raw := audio.readframes(BLOCK_FRAMES):
            samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
            block_end = audio.tell()
            if len(samples) >= SAMPLE_RATE // 10:
                offset = frames_read / SAMPLE_RATE
                for segment in model.recognize(samples, sample_rate=SAMPLE_RATE, batch_size=1):
                    # Let the next block recognize speech that reaches this block's edge.
                    if block_end < total_frames and segment.end >= len(samples) / SAMPLE_RATE - 0.15:
                        restart = frames_read + round(segment.start * SAMPLE_RATE)
                        if frames_read < restart < block_end:
                            audio.setpos(restart)
                            break
                    text = segment.text
                    if glossary is not None:
                        text = (
                            glossary.apply(text, segment.tokens, segment.logprobs)
                            if use_confidence else glossary.apply(text)
                        )
                    text = text.strip()
                    if text:
                        start = timestamp(offset + segment.start)
                        end = timestamp(offset + segment.end)
                        transcript.write(f"[{start} – {end}] {text}\n")
                    percent = min(99, int((frames_read + segment.end * SAMPLE_RATE) * 100 / total_frames))
                    if percent > last_percent:
                        print(json.dumps({"percent": percent}), flush=True)
                        last_percent = percent
            frames_read = audio.tell()
            percent = min(99, frames_read * 100 // total_frames)
            if percent > last_percent:
                print(json.dumps({"percent": percent}), flush=True)
                last_percent = percent


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("models", type=Path)
    parser.add_argument("--audio", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--glossary", type=Path)
    args = parser.parse_args()
    if (args.audio is None) != (args.output is None):
        parser.error("--audio and --output must be used together")
    model = load_models(args.models)
    if args.audio is not None:
        glossary = None
        if args.glossary is not None:
            try:
                _, terms = parse_glossary(args.glossary.read_bytes())
            except (OSError, GlossaryFormatError):
                # The optional local glossary may be absent, removed, or edited externally.
                pass
            else:
                glossary = GlossaryMatcher(terms)
        transcribe(model, args.audio, args.output, glossary)


if __name__ == "__main__":
    main()
