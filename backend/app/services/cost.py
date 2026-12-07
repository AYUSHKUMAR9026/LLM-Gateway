import math
from decimal import ROUND_HALF_UP, Decimal, localcontext

from app.schemas.chat import ChatRequest, Usage


def calculate_cost(
    prompt: int, completion: int, input_price: Decimal, output_price: Decimal
) -> Decimal:
    if prompt < 0 or completion < 0 or not input_price.is_finite() or not output_price.is_finite():
        raise ValueError("Invalid token count or price")
    if input_price < 0 or output_price < 0:
        raise ValueError("Prices must be nonnegative")
    with localcontext() as context:
        context.prec = 60
        return ((prompt * input_price + completion * output_price) / Decimal(1_000_000)).quantize(
            Decimal("0.00000001"), rounding=ROUND_HALF_UP
        )


def estimate_tokens(text: str) -> int:
    """Approximate one token per four UTF-8 bytes, rounded up; not a billing tokenizer."""
    return math.ceil(len(text.encode("utf-8")) / 4)


def estimate_usage(request: ChatRequest, output: str) -> Usage:
    prompt = sum(estimate_tokens(m.content) + 4 for m in request.messages) + 2
    completion = estimate_tokens(output)
    return Usage(
        prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
    )
