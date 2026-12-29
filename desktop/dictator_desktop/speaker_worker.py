"""Native model calls run outside the GUI and GigaAM processes."""

import argparse
import json
import sys
import wave
from contextlib import ExitStack
from pathlib import Path


def diarize(model_path, audio, library, output):
    import numpy as np

    sys.path.insert(0, str(library))
    from transcribe_cpp import Model

    with (Model(model_path, backend="cpu") as model, model.diarize_session(n_threads=2) as session,
          session.stream() as stream, wave.open(str(audio), "rb") as wav):
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (16000, 1, 2):
            raise ValueError("Expected 16 kHz mono PCM.")
        while raw := wav.readframes(30 * 16000):
            stream.feed(np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768)
            print(json.dumps({"percent": min(99, wav.tell() * 100 / wav.getnframes())}), flush=True)
        turns = stream.flush().segments
    output.write_text(json.dumps([[s.t0_ms, s.t1_ms, s.speaker_id] for s in turns]), encoding="utf-8")


def embed(model_path, directory, request, output):
    import numpy as np
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    session = ort.InferenceSession(str(model_path), sess_options=opts, providers=["CPUExecutionProvider"])
    result = {}
    with ExitStack() as stack:
        tracks = {path.stem: stack.enter_context(wave.open(str(path), "rb"))
                  for path in directory.glob("*.wav")}
        for index, (speaker, intervals) in enumerate(request.items(), 1):
            chunks = []
            for role, start, end in intervals:
                wav = tracks[role]
                start, end = max(0, start * 16), min(end * 16, wav.getnframes())
                if end > start:
                    wav.setpos(start)
                    chunks.append(np.frombuffer(wav.readframes(end - start), dtype="<i2"))
            if sum(len(chunk) for chunk in chunks) >= 8 * 16000:
                signal = np.concatenate(chunks).reshape(1, -1).astype(np.float32) / 32768
                vector = session.run(None, {"waveform": signal})[0].reshape(-1)
                norm = np.linalg.norm(vector)
                if vector.shape == (192,) and np.isfinite(norm) and norm > 0:
                    result[speaker] = (vector / norm).tolist()
            print(json.dumps({"percent": index * 100 / len(request)}), flush=True)
    output.write_text(json.dumps(result), encoding="utf-8")



def verify_echo(mic_path, output_path, request, result):
    import numpy as np

    def samples(wav, first, last):
        wav.setpos(min(wav.getnframes(), first * 16))
        raw = wav.readframes((last - first) * 16)
        # Compare downsampled waveforms at 2 kHz.
        signal = np.frombuffer(raw, dtype="<i2")
        usable = len(signal) // 8 * 8
        return signal[:usable].reshape(-1, 8).mean(axis=1)

    echoes = set()
    with wave.open(str(mic_path), "rb") as mic, wave.open(str(output_path), "rb") as remote:
        for i, (index, start, end, other) in enumerate(request, 1):
            audio = samples(mic, start, end)
            left = max(0, min(start - 500, other - 100))
            room = samples(remote, left, min(start + 150, other + 150) + end - start)
            if 2000 <= len(audio) <= len(room):
                audio -= audio.mean()
                norm = np.linalg.norm(audio)
                size = len(audio)
                nfft = 1 << (size + len(room) - 1).bit_length()
                correlation = np.fft.irfft(np.fft.rfft(room, nfft) * np.fft.rfft(audio, nfft).conj(), nfft)
                prefix = np.r_[0, np.cumsum(room)]
                energy = np.r_[0, np.cumsum(room * room)]
                window = energy[size:] - energy[:-size] - (prefix[size:] - prefix[:-size]) ** 2 / size
                scale = norm * np.sqrt(np.maximum(window, 0))
                valid = scale > 1
                scores = np.divide(correlation[:len(scale)], scale, where=valid, out=np.zeros_like(scale))
                offset = scores.argmax()
                # Allow small boundary differences in ASR timestamps.
                if scores[offset] >= .9 and -40 <= start - (left + offset / 2) <= 500:
                    echoes.add(index)
            print(json.dumps({"percent": i * 100 / len(request)}), flush=True)
    result.write_text(json.dumps(sorted(echoes)), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("diarize", "embed", "echo"))
    parser.add_argument("model", type=Path)
    parser.add_argument("audio", type=Path)
    parser.add_argument("auxiliary", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.operation == "diarize":
        diarize(args.model, args.audio, args.auxiliary, args.output)
    else:
        request = json.loads(args.auxiliary.read_text(encoding="utf-8"))
        if args.operation == "embed":
            embed(args.model, args.audio, request, args.output)
        else:
            verify_echo(args.model, args.audio, request, args.output)


if __name__ == "__main__":
    main()
