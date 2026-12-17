"""ProjectStore mixin: audio-file telemetry and audition WAV slices."""
from __future__ import annotations

import tempfile
import uuid
from pathlib import Path

from ..core import audio_metrics


class AudioMixin:
    def inspect_audio(self, project_id: str, rel: str, *, start_seconds: float | None = None,
                      end_seconds: float | None = None, segment_seconds: float = 1.0) -> dict:
        path, _ = self.audio_entry(project_id, rel)
        result = audio_metrics.inspect_audio(path, start_seconds=start_seconds, end_seconds=end_seconds,
                                             segment_seconds=segment_seconds)
        result["file"] = rel
        return result

    def audition_audio(self, project_id: str, rel: str, *, start_seconds: float | None = None,
                       end_seconds: float | None = None) -> Path:
        audio_path, _ = self.audio_entry(project_id, rel)
        if self.read_only:
            cache_dir = Path(tempfile.gettempdir()) / "drumscribe-readonly-cache" / project_id / "audition"
        else:
            cache_dir = self.project_dir(project_id) / ".cache" / "audition"
        st = audio_path.stat()
        key = uuid.uuid5(uuid.NAMESPACE_URL,
                         f"{audio_path}:{st.st_mtime_ns}:{st.st_size}:{rel}:{start_seconds}:{end_seconds}")
        out = cache_dir / f"{key.hex[:16]}.wav"
        if out.is_file() and out.stat().st_size > 0:
            return out
        cache_dir.mkdir(parents=True, exist_ok=True)
        audio_metrics.write_wav_slice(audio_path, out, start_seconds=start_seconds, end_seconds=end_seconds)
        return out
