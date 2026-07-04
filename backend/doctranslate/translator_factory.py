"""Builds the translator used for PDF translation, optionally chaining a few
free models (Gemini, OpenRouter) ahead of the configured (usually paid)
translator.

Both providers expose an OpenAI-compatible API, so each free model is just
another OpenAITranslator instance pointed at that provider's endpoint --
no new client code needed, just another link in a FallbackTranslator chain.

Gemini free tier (https://ai.google.dev/gemini-api/docs/pricing): only the
Flash / Flash-Lite family is free (2.5 Pro is paid-only). Exact RPM/RPD
limits vary by account and aren't published as fixed numbers -- check
https://aistudio.google.com/rate-limit for the live values on your account.

OpenRouter free tier (https://openrouter.ai/docs/faq): all `:free` models
share ONE global quota -- 50 requests/day with no credits purchased, 1000/day
with $10+ in credits. Once exhausted for the day every subsequent call falls
through to the next link in the chain.

Every free-tier link uses a small max_retry_attempts so a persistent 429
(quota exhausted) fails in a couple seconds instead of retrying for minutes
before the chain can move on -- see OpenAITranslator.max_retry_attempts.
"""

import logging
import os

from babeldoc.translator.translator import FallbackTranslator
from babeldoc.translator.translator import OpenAITranslator

logger = logging.getLogger("DocTranslate")

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

# Flash / Flash-Lite are the free-tier-eligible Gemini models (2.5 Pro is
# paid-only). Best (highest quality) first -- translation doesn't need Pro.
GEMINI_FREE_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
]

# General-purpose (not coding-specific) free models, best first. Free-tier
# availability/naming changes over time -- check https://openrouter.ai/collections/free-models
# if these start erroring with "model not found".
OPENROUTER_FREE_MODELS = [
    "google/gemma-4-31b-it:free",
    "openai/gpt-oss-120b:free",
]

# How many attempts a free-tier chain link gets before the chain moves on.
# Kept low: a 429 from an exhausted daily quota won't be fixed by retrying,
# and the default budget of 100 attempts (~25 min of backoff) would stall
# the whole document once the daily free quota runs out.
FREE_MODEL_MAX_RETRY_ATTEMPTS = 2


def _free_translators(lang_in, lang_out, ignore_cache) -> list[OpenAITranslator]:
    translators = []

    gemini_key = os.environ.get("GOOGLE_API_KEY")
    if gemini_key:
        for free_model in GEMINI_FREE_MODELS:
            translators.append(
                OpenAITranslator(
                    lang_in=lang_in,
                    lang_out=lang_out,
                    model=free_model,
                    base_url=GEMINI_BASE_URL,
                    api_key=gemini_key,
                    ignore_cache=ignore_cache,
                    max_retry_attempts=FREE_MODEL_MAX_RETRY_ATTEMPTS,
                    # Gemini 2.5's default "thinking" mode otherwise spends
                    # the whole max_tokens budget reasoning and returns an
                    # empty/truncated translation -- "none" only works on
                    # 2.5 models (not Pro, not Gemini 3), which matches
                    # GEMINI_FREE_MODELS above.
                    reasoning_effort="none",
                )
            )
        logger.info(
            f"GOOGLE_API_KEY set: chaining free Gemini models ({', '.join(GEMINI_FREE_MODELS)})."
        )

    openrouter_key = os.environ.get("OPENROUTER_API_KEY")
    if openrouter_key:
        for free_model in OPENROUTER_FREE_MODELS:
            translators.append(
                OpenAITranslator(
                    lang_in=lang_in,
                    lang_out=lang_out,
                    model=free_model,
                    base_url=OPENROUTER_BASE_URL,
                    api_key=openrouter_key,
                    ignore_cache=ignore_cache,
                    max_retry_attempts=FREE_MODEL_MAX_RETRY_ATTEMPTS,
                )
            )
        logger.info(
            f"OPENROUTER_API_KEY set: chaining free OpenRouter models ({', '.join(OPENROUTER_FREE_MODELS)})."
        )

    return translators


def build_translator(
    lang_in: str,
    lang_out: str,
    model: str,
    base_url: str,
    api_key: str,
    ignore_cache: bool = False,
    think: bool | None = None,
):
    """Build the primary (usually paid) translator, and -- if GOOGLE_API_KEY
    and/or OPENROUTER_API_KEY are set in the environment -- put it last in a
    fallback chain behind their free models (Gemini tried before OpenRouter:
    its free-tier quota is per-project and generally more generous than
    OpenRouter's shared 50/day).
    """
    primary = OpenAITranslator(
        lang_in=lang_in,
        lang_out=lang_out,
        model=model,
        base_url=base_url,
        api_key=api_key,
        ignore_cache=ignore_cache,
        think=think,
    )

    free_translators = _free_translators(lang_in, lang_out, ignore_cache)
    if not free_translators:
        return primary

    logger.info(f"Free-model fallback chain active; falling back to {model} last.")
    return FallbackTranslator([*free_translators, primary])
