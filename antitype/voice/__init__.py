"""Local voice synthesis adapters."""

__all__ = ["QwenLiveKitTTS", "QwenVoiceSynthesizer", "wrap_livekit_tts"]


def __getattr__(name):
    if name in __all__:
        from . import qwen_tts
        return getattr(qwen_tts, name)
    raise AttributeError(name)
