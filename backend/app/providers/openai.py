from app.providers.compatible import CompatibleProvider


class OpenAIProvider(CompatibleProvider):
    """OpenAI native Chat Completions endpoint; system/developer roles pass through."""
