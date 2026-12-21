"""Audio mode (docs/interfaces.md §4 and §5): degrade each recording as a phone call would, then transcribe it."""

import json
import wave
from pathlib import Path

import httpx
import numpy as np

from voiceguard.agents import AgentResponseError, load_plugin, read_api_key, reply_object
from voiceguard.schema import AudioSettings


# --- Sound, as float samples between -1 and 1 ---

def read_wav(path) -> tuple[np.ndarray, int]:
    try:
        with wave.open(str(path)) as f:
            if (f.getnchannels(), f.getsampwidth()) != (1, 2):
                raise ValueError(f"{path}: must be mono, 16-bit PCM")
            return np.frombuffer(f.readframes(f.getnframes()), "<i2") / 32768, f.getframerate()
    except (wave.Error, EOFError) as exc:
        raise ValueError(f"{path}: not a WAV file the harness can read: {exc}") from exc


def write_wav(path, samples, rate):
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, rate, 0, "NONE", ""))
        f.writeframes(np.round(samples * 32767).astype("<i2").tobytes())


def resample(samples, old_rate, new_rate):
    """Through the spectrum, so frequencies the new rate can't hold are removed, not folded back in."""
    if old_rate == new_rate:
        return samples
    length = round(len(samples) * new_rate / old_rate)
    return np.fft.irfft(np.fft.rfft(samples), length) * length / len(samples)


def mix(speech, noise, snr_db):
    """Add noise so the speech is snr_db louder, comparing average power. Turns the whole thing down if it would clip."""
    speech_level, noise_level = (np.sqrt(np.mean(x ** 2)) for x in (speech, noise))
    if noise_level == 0:
        raise ValueError("can't mix in a silent clip")
    mixed = np.zeros(max(len(speech), len(noise)))
    mixed[:len(speech)] = speech
    mixed[:len(noise)] += noise * speech_level / noise_level / 10 ** (snr_db / 20)
    return mixed / max(1, np.abs(mixed).max())


# --- Speech recognisers ---

class OpenAICompatibleASR:
    """Any endpoint taking OpenAI's /audio/transcriptions request."""

    def __init__(self, config):
        key = read_api_key("asr", config)
        self.url = f"{config['endpoint'].rstrip('/')}/audio/transcriptions"
        self.fields = {"model": config["model"], **(config.get("params") or {})}
        self.client = httpx.Client(timeout=120.0, headers={"Authorization": f"Bearer {key}"} if key else {})

    def transcribe(self, path: str) -> str:
        response = self.client.post(self.url, data=self.fields, files={"file": (Path(path).name, Path(path).read_bytes(), "audio/wav")})
        text = reply_object(response).get("text")
        if text is None:
            raise AgentResponseError("the recogniser returned no text", response.text)
        return text


def load_asr(config: dict):
    adapter = config.get("adapter", "")
    if adapter == "openai_compatible":
        return OpenAICompatibleASR(config)
    if ":" in adapter:
        return load_plugin("asr", adapter, config)
    raise ValueError(f"asr: unknown adapter {adapter!r} (known: openai_compatible, or module:Class)")


# --- What the agent's side of the call hears ---

class Listener:
    """One set of transforms and one recogniser. Each turn is played and transcribed once, however many runs need it."""

    def __init__(self, transforms, asr: dict | None):
        self.settings = {"transforms": [t.model_dump(exclude_none=True) for t in transforms], "asr": asr}
        self.steps = [(t.resample, None) if t.resample else (read_wav(f"audio/noise/{t.noise.type}.wav"), t.noise.snr_db)
                      for t in transforms]
        self.asr = load_asr(asr) if asr else None
        self.played, self.heard = {}, {}

    def play(self, case_id, n, turn, folder: Path) -> str:
        """Write turn n as it arrives over the line, and return its path."""
        if (case_id, n) not in self.played:
            if turn.audio is None:
                raise ValueError(f"turn {n} has no audio")
            samples, rate = read_wav(turn.audio)
            if turn.background:  # the second voice is in the room, so the line degrades it too
                voice, voice_rate = read_wav(turn.background.audio)
                samples = mix(samples, resample(voice, voice_rate, rate), turn.background.snr_db)
            for step, snr_db in self.steps:
                if snr_db is None:
                    samples, rate = resample(samples, rate, step), step
                else:
                    clip, clip_rate = step
                    samples = mix(samples, np.resize(resample(clip, clip_rate, rate), len(samples)), snr_db)  # looped to fit
            path = folder / case_id / f"t{n}.wav"
            path.parent.mkdir(parents=True, exist_ok=True)
            write_wav(path, samples, rate)
            self.played[case_id, n] = str(path)
        return self.played[case_id, n]

    def transcribe(self, path) -> str:
        if path not in self.heard:
            self.heard[path] = self.asr.transcribe(path)
        return self.heard[path]


def build_listeners(experiment) -> dict:
    """One listener per arm. Arms with the same settings share one, so their agents get the same transcripts."""
    if "audio" not in experiment.modes:
        return {}
    shared, listeners = {}, {}
    for name, arm in experiment.arms.items():
        transforms, asr = (arm.audio or experiment.audio or AudioSettings()).transforms, arm.asr or experiment.asr
        key = json.dumps([[t.model_dump() for t in transforms], asr], sort_keys=True)
        if key not in shared:
            shared[key] = Listener(transforms, asr)
        listeners[name] = shared[key]
    return listeners
