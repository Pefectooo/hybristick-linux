"""Lightweight synthesized WAV sound cues using Python stdlib only."""

from __future__ import annotations

import math
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import wave
from pathlib import Path
from typing import List, Optional, Tuple


class SoundCues:
    """Plays short rising/falling chimes when macros resume or pause."""

    def __init__(self) -> None:
        self._player = self._find_player()
        uid_suffix = f"-{os.getuid()}" if hasattr(os, "getuid") else ""
        self._temp_dir = Path(tempfile.gettempdir()) / f"game-macro-assistant-sfx{uid_suffix}"
        self._resume_wav: Optional[Path] = None
        self._pause_wav: Optional[Path] = None
        if self._player:
            self._prepare_wavs()

    @staticmethod
    def _find_player() -> Optional[str]:
        for cmd in ("pw-play", "paplay", "aplay"):
            if shutil.which(cmd):
                return cmd
        return None

    @staticmethod
    def _write_chime(path: Path, notes: List[Tuple[float, float]]) -> None:
        sample_rate = 22050
        frames = bytearray()
        for freq, duration_s in notes:
            count = int(sample_rate * duration_s)
            for i in range(count):
                t = i / sample_rate
                env = min(1.0, i / 120.0) * min(1.0, (count - i) / 400.0)
                sample = 0.22 * env * math.sin(2.0 * math.pi * freq * t)
                frames.extend(struct.pack("<h", int(sample * 32767)))
        with wave.open(str(path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(bytes(frames))

    def _prepare_wavs(self) -> None:
        try:
            self._temp_dir.mkdir(parents=True, exist_ok=True)
            resume_path = self._temp_dir / "resume.wav"
            pause_path = self._temp_dir / "pause.wav"
            self._write_chime(resume_path, [(523.25, 0.065), (659.25, 0.095)])
            self._write_chime(pause_path, [(587.33, 0.065), (392.00, 0.105)])
            self._resume_wav = resume_path
            self._pause_wav = pause_path
        except OSError:
            self._resume_wav = None
            self._pause_wav = None

    def play(self, active: bool) -> None:
        wav = self._resume_wav if active else self._pause_wav
        if not self._player or not wav or not wav.exists():
            return

        def _run() -> None:
            try:
                args = [self._player]
                if self._player == "aplay":
                    args.append("-q")
                args.append(str(wav))
                subprocess.run(
                    args,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                    check=False,
                )
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()
