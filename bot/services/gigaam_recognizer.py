from __future__ import annotations

from typing import Any


class GigaAMRecognizer:
    """GigaAM-v4 RNNT on CPU, returning the raw Russian transcription."""

    def __init__(self, models_dir: str, threads: int):
        import torch
        from gigaam.onnx_utils import load_onnx
        from hydra.utils import instantiate

        torch.set_num_threads(threads)
        settings = {"provider": "CPUExecutionProvider", "num_threads": threads}
        self._sessions, self._config = load_onnx(models_dir, "v4_rnnt", **settings)
        self._vad = load_onnx(models_dir, "vad", **settings)
        self._preprocessor = instantiate(self._config.preprocessor)

    def transcribe(self, audio_path: str) -> dict[str, Any]:
        import torch
        from gigaam import load_audio
        from gigaam.onnx_utils import infer_onnx

        with torch.inference_mode():
            waveform = load_audio(audio_path)
            long_form = len(waveform) > 30 * 16_000
            results = infer_onnx(
                [audio_path if long_form else waveform], self._config, self._sessions,
                preprocessor=self._preprocessor, vad=self._vad if long_form else None,
                language="ru", batch_size=4, progress=False,
            )
        return {"text": results["raw"][0]}
