import contextlib
import logging
import threading
import time
import unicodedata
from abc import ABC
from abc import abstractmethod

import httpx
import openai
from tenacity import before_sleep_log
from tenacity import retry
from tenacity import retry_if_exception_type
from tenacity import stop_after_attempt
from tenacity import wait_exponential

from babeldoc.babeldoc_exception.BabelDOCException import ContentFilterError
from babeldoc.translator.cache import TranslationCache
from babeldoc.utils.atomic_integer import AtomicInteger


class TransientLLMResponseError(RuntimeError):
    """Raised for a response that must never be treated as a valid
    translation but also isn't the provider raising an error itself --
    truncated (finish_reason=length) or blank content. Retried a handful of
    times (see _stop_llm_retry) then left to the caller's existing
    fallback/keep-original-text handling; see do_llm_translate."""


def _max_retry_attempts(retry_state) -> int:
    """Read the per-instance retry budget (self.max_retry_attempts) off the
    bound method call -- lets a FallbackTranslator chain member (e.g. a
    free-tier OpenRouter model) be configured to fail fast on a persistent
    429 instead of retrying for up to ~25 minutes before the chain can move
    to the next provider."""
    self_obj = retry_state.args[0] if retry_state.args else None
    return getattr(self_obj, "max_retry_attempts", 100)


def _stop_llm_retry(retry_state) -> bool:
    """Cap TransientLLMResponseError at a few attempts -- unlike rate
    limiting, a provider that's genuinely struggling (not just a one-off
    glitch) won't be fixed by hammering it another 99 times, and doing so
    turned a ~2 minute document into a 60+ minute one in practice."""
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    max_attempts = _max_retry_attempts(retry_state)
    if isinstance(exc, TransientLLMResponseError):
        return retry_state.attempt_number >= min(3, max_attempts)
    return retry_state.attempt_number >= max_attempts


def _stop_rate_limit_retry(retry_state) -> bool:
    return retry_state.attempt_number >= _max_retry_attempts(retry_state)

logger = logging.getLogger(__name__)


LANGUAGE_CODE_TO_NAME = {
    "vi": "Vietnamese",
    "en": "English",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "ru": "Russian",
    "it": "Italian",
    "pt": "Portuguese",
}


def remove_control_characters(s):
    return "".join(ch for ch in s if unicodedata.category(ch)[0] != "C")


def clean_llm_translation_meta(text: str) -> str:
    if not text:
        return text
    text = text.strip()
    # Remove thinking/reasoning blocks
    if "<think>" in text:
        if "</think>" in text:
            parts = text.split("</think>", 1)
            if len(parts) > 1:
                text = parts[1].strip()
        else:
            parts = text.split("<think>", 1)
            if len(parts) > 1:
                text = ""
                
    if not text:
        return text
        
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    if len(lines) > 1:
        debate_keywords = ["最终确认", "最终确定", "更正", "最终翻译", "翻译如下", "翻译为", "翻译应为", "翻译应调整", "正确翻译", "最终", "這裡翻譯", "这里翻译"]
        has_debate = any(any(kw in line for kw in debate_keywords) for line in lines)
        if has_debate:
            for line in reversed(lines):
                if "->" in line:
                    parts = line.split("->")
                    last_part = parts[-1].strip()
                    if last_part:
                        return last_part
                for kw in debate_keywords:
                    if line.startswith(kw) and (":" in line or "：" in line):
                        idx = line.find(":")
                        if idx == -1:
                            idx = line.find("：")
                        content = line[idx+1:].strip()
                        if content:
                            return content
            last_line = lines[-1]
            if "->" in last_line:
                return last_line.split("->")[-1].strip()
            for kw in debate_keywords:
                if last_line.startswith(kw) and (":" in last_line or "：" in last_line):
                    idx = last_line.find(":")
                    if idx == -1:
                        idx = last_line.find("：")
                    return last_line[idx+1:].strip()
            return last_line

    return text



class RateLimiter:
    """
    A rate limiter using the leaky bucket algorithm to ensure a smooth, constant rate of requests.
    This implementation is thread-safe and robust against system clock changes.
    """

    def __init__(self, max_qps: int):
        if max_qps <= 0:
            raise ValueError("max_qps must be a positive number")
        self.max_qps = max_qps
        self.min_interval = 1.0 / max_qps
        self.lock = threading.Lock()
        # Use monotonic time to prevent issues with system time changes
        self.next_request_time = time.monotonic()

    def wait(self, _rate_limit_params: dict = None):
        """
        Blocks until the next request can be processed, ensuring the rate limit is not exceeded.
        """
        with self.lock:
            now = time.monotonic()

            wait_duration = self.next_request_time - now
            if wait_duration > 0:
                time.sleep(wait_duration)

            # Update the next allowed request time.
            # If the limiter has been idle, the next request should start from 'now'.
            now = time.monotonic()
            self.next_request_time = (
                max(self.next_request_time, now) + self.min_interval
            )

    def set_max_qps(self, max_qps: int):
        """
        Updates the maximum queries per second. This operation is thread-safe.
        """
        if max_qps <= 0:
            raise ValueError("max_qps must be a positive number")
        with self.lock:
            self.max_qps = max_qps
            self.min_interval = 1.0 / max_qps


_translate_rate_limiter = RateLimiter(5)


def set_translate_rate_limiter(max_qps):
    _translate_rate_limiter.set_max_qps(max_qps)


class BaseTranslator(ABC):
    # Due to cache limitations, name should be within 20 characters.
    # cache.py: translate_engine = CharField(max_length=20)
    name = "base"
    lang_map = {}

    def __init__(self, lang_in, lang_out, ignore_cache):
        self.ignore_cache = ignore_cache
        lang_in = self.lang_map.get(lang_in.lower(), lang_in)
        lang_out = self.lang_map.get(lang_out.lower(), lang_out)
        self.lang_in = lang_in
        self.lang_out = lang_out

        self.cache = TranslationCache(
            self.name,
            {
                "lang_in": lang_in,
                "lang_out": lang_out,
            },
        )

        self.translate_call_count = 0
        self.translate_cache_call_count = 0

    def __del__(self):
        with contextlib.suppress(Exception):
            logger.info(
                f"{self.name} translate call count: {self.translate_call_count}"
            )
            logger.info(
                f"{self.name} translate cache call count: {self.translate_cache_call_count}",
            )

    def add_cache_impact_parameters(self, k: str, v):
        """
        Add parameters that affect the translation quality to distinguish the translation effects under different parameters.
        :param k: key
        :param v: value
        """
        self.cache.add_params(k, v)

    def translate(self, text, ignore_cache=False, rate_limit_params: dict = None):
        """
        Translate the text, and the other part should call this method.
        :param text: text to translate
        :return: translated text
        """
        self.translate_call_count += 1
        if not (self.ignore_cache or ignore_cache):
            try:
                cache = self.cache.get(text)
                if cache is not None:
                    self.translate_cache_call_count += 1
                    return cache
            except Exception as e:
                logger.debug(f"try get cache failed, ignore it: {e}")
        _translate_rate_limiter.wait()
        translation = self.do_translate(text, rate_limit_params)
        # Never cache a blank/empty result: a transient API glitch (empty
        # content, dropped connection) would otherwise be remembered forever
        # via the (engine, params, original_text) cache key, permanently
        # deleting that paragraph from every future translation.
        if not (self.ignore_cache or ignore_cache) and translation:
            self.cache.set(text, translation)
        return translation

    def llm_translate(self, text, ignore_cache=False, rate_limit_params: dict = None):
        """
        Translate the text, and the other part should call this method.
        :param text: text to translate
        :return: translated text
        """
        self.translate_call_count += 1
        if not (self.ignore_cache or ignore_cache):
            try:
                cache = self.cache.get(text)
                if cache is not None:
                    self.translate_cache_call_count += 1
                    return cache
            except Exception as e:
                logger.debug(f"try get cache failed, ignore it: {e}")
        _translate_rate_limiter.wait()
        translation = self.do_llm_translate(text, rate_limit_params)
        # Never cache a blank/empty result -- see the comment in translate()
        # above. This was observed causing whole paragraphs (and whole
        # batches, in the JSON multi-paragraph path) to permanently vanish
        # from output after a single empty API response.
        if not (self.ignore_cache or ignore_cache) and translation:
            try:
                self.cache.set(text, translation)
            except Exception as e:
                logger.debug(
                    f"try set cache failed, ignore it: {e}, text: {text}, translation: {translation}"
                )
        return translation

    @abstractmethod
    def do_llm_translate(self, text, rate_limit_params: dict = None):
        """
        Actual translate text, override this method
        :param text: text to translate
        :return: translated text
        """
        raise NotImplementedError

    @abstractmethod
    def do_translate(self, text, rate_limit_params: dict = None):
        """
        Actual translate text, override this method
        :param text: text to translate
        :return: translated text
        """
        logger.critical(
            f"Do not call BaseTranslator.do_translate. "
            f"Translator: {self}. "
            f"Text: {text}. ",
        )
        raise NotImplementedError

    def __str__(self):
        return f"{self.name} {self.lang_in} {self.lang_out} {self.model}"

    def get_rich_text_left_placeholder(self, placeholder_id: int | str):
        return f"<b{placeholder_id}>"

    def get_rich_text_right_placeholder(self, placeholder_id: int | str):
        return f"</b{placeholder_id}>"

    def get_formular_placeholder(self, placeholder_id: int | str):
        return self.get_rich_text_left_placeholder(placeholder_id)


class OpenAITranslator(BaseTranslator):
    # https://github.com/openai/openai-python
    name = "openai"

    def __init__(
        self,
        lang_in,
        lang_out,
        model,
        base_url=None,
        api_key=None,
        ignore_cache=False,
        enable_json_mode_if_requested=False,
        send_dashscope_header=False,
        send_temperature=True,
        reasoning=None,
        think=None,
        reasoning_effort=None,
        max_retry_attempts=100,
    ):
        super().__init__(lang_in, lang_out, ignore_cache)
        # Lets a translator used as one link in a FallbackTranslator chain
        # (e.g. a free-tier OpenRouter model) fail fast instead of retrying
        # a persistent daily-quota 429 for up to ~25 minutes (100 attempts x
        # up to 15s backoff) before the chain can move to the next provider.
        self.max_retry_attempts = max_retry_attempts
        self.options = {"temperature": 0}  # 随机采样可能会打断公式标记
        self.extra_body = {}
        # if 'gpt-5' in model and 'gpt-5-chat' not in model:
        #     self.extra_body['reasoning'] = {
        #         "effort": "minimal"
        #     }
        #     self.add_cache_impact_parameters("reasoning-effort", 'minimal')
        self.reasoning = reasoning
        # Ollama's `think` toggle (distinct from the OpenAI `reasoning.effort`
        # schema above) -- disables the <think> block on reasoning-capable
        # local models like Gemma 4 so they skip the extra latency/tokens.
        self.think = think
        # Gemini's OpenAI-compat endpoint uses a flat top-level
        # "reasoning_effort" field to control/disable its default "thinking"
        # mode -- a different shape from the nested `reasoning: {effort}`
        # field above (that one's OpenAI's own reasoning-model schema).
        # Without this, Gemini 2.5 Flash spends the whole max_tokens budget
        # on thinking and returns an empty/truncated answer.
        self.reasoning_effort = reasoning_effort
        self.client = openai.OpenAI(
            base_url=base_url,
            api_key=api_key,
            http_client=httpx.Client(
                limits=httpx.Limits(
                    max_connections=None, max_keepalive_connections=None
                ),
                timeout=600,
            ),
        )
        if send_temperature:
            self.add_cache_impact_parameters("temperature", self.options["temperature"])
        self.model = model
        self.enable_json_mode_if_requested = enable_json_mode_if_requested
        self.send_dashscope_header = send_dashscope_header
        self.send_temperature = send_temperature
        self.add_cache_impact_parameters("model", self.model)
        self.add_cache_impact_parameters("prompt", self.prompt(""))
        if self.reasoning:
            self.extra_body["reasoning"] = {"effort": self.reasoning}
            self.add_cache_impact_parameters("reasoning", self.reasoning)
        if self.reasoning_effort:
            self.extra_body["reasoning_effort"] = self.reasoning_effort
            self.add_cache_impact_parameters("reasoning_effort", self.reasoning_effort)
        if self.think is not None:
            self.extra_body["think"] = self.think
            self.add_cache_impact_parameters("think", self.think)
        if self.enable_json_mode_if_requested:
            self.add_cache_impact_parameters(
                "enable_json_mode_if_requested", self.enable_json_mode_if_requested
            )
        self.token_count = AtomicInteger()
        self.prompt_token_count = AtomicInteger()
        self.completion_token_count = AtomicInteger()
        self.cache_hit_prompt_token_count = AtomicInteger()

    @retry(
        retry=retry_if_exception_type(openai.RateLimitError),
        stop=_stop_rate_limit_retry,
        wait=wait_exponential(multiplier=1, min=1, max=15),
        before_sleep=before_sleep_log(logger, logging.WARNING),
    )
    def do_translate(self, text, rate_limit_params: dict = None) -> str:
        options = {}
        if self.send_temperature:
            options.update(self.options)

        response = self.client.chat.completions.create(
            model=self.model,
            **options,
            messages=self.prompt(text),
            extra_body=self.extra_body,
        )
        self.update_token_count(response)
        result = response.choices[0].message.content.strip()
        return clean_llm_translation_meta(result)

    def prompt(self, text):
        lang_name = LANGUAGE_CODE_TO_NAME.get(self.lang_out.lower(), self.lang_out)
        return [
            {
                "role": "system",
                "content": (
                    f"You are a professional, authentic {lang_name} native machine translation engine. "
                    f"Output ONLY the translated text in {lang_name}. "
                    "Do NOT explain your changes, do NOT write any notes or annotations, and under no circumstances output Chinese or English meta-comments. "
                    "If the input is already in the target language or is a code/placeholder/proper noun, output it exactly as-is without any modifications."
                ),
            },
            {
                "role": "user",
                "content": f"{text}",
            },
        ]

    @retry(
        retry=retry_if_exception_type(
            (openai.RateLimitError, TransientLLMResponseError)
        ),
        stop=_stop_llm_retry,
        wait=wait_exponential(multiplier=1, min=1, max=15),
        before_sleep=before_sleep_log(logger, logging.WARNING),
    )
    def do_llm_translate(self, text, rate_limit_params: dict = None):
        if text is None:
            return None

        options = {}
        if self.send_temperature:
            options.update(self.options)
        if self.enable_json_mode_if_requested and rate_limit_params.get(
            "request_json_mode", False
        ):
            options["response_format"] = {"type": "json_object"}

        extra_headers = {}
        if self.send_dashscope_header:
            extra_headers["X-DashScope-DataInspection"] = (
                '{"input": "disable", "output": "disable"}'
            )
        messages = []
        if isinstance(text, str) and ("You are a professional" in text or "## Structure Rules" in text or "## Rules" in text):
            split_marker = None
            user_prefix = "Here is the input:\n"
            if "\nInput:\n" in text:
                split_marker = "\nInput:\n"
            elif "## Here is the input:\n" in text:
                split_marker = "## Here is the input:\n"
            elif "## Here is the input:" in text:
                split_marker = "## Here is the input:"
            elif "Now translate the following text:\n\n" in text:
                split_marker = "Now translate the following text:\n\n"
                user_prefix = ""
            elif "Now translate the following text:\n" in text:
                split_marker = "Now translate the following text:\n"
                user_prefix = ""
            elif "Now translate the following text:" in text:
                split_marker = "Now translate the following text:"
                user_prefix = ""
            
            if split_marker:
                parts = text.split(split_marker, 1)
                system_content = parts[0].strip()
                user_content = parts[1].strip()
                messages = [
                    {"role": "system", "content": system_content},
                    {"role": "user", "content": f"{user_prefix}{user_content}"}
                ]
            else:
                messages = [
                    {"role": "user", "content": text}
                ]
        else:
            messages = [
                {"role": "user", "content": text}
            ]

        try:
            response = self.client.chat.completions.create(
                model=self.model,
                **options,
                max_tokens=2048,
                messages=messages,
                extra_headers=extra_headers,
                extra_body=self.extra_body,
            )
            self.update_token_count(response)
            if response.choices[0].finish_reason == "length":
                # The model hit max_tokens mid-generation (degenerate
                # repetition loop, or an oversized batch) -- the text is
                # truncated mid-sentence/mid-JSON. Retry via the @retry
                # decorator instead of silently accepting cut-off content.
                raise TransientLLMResponseError(
                    "LLM response truncated (finish_reason=length); retrying."
                )
            result = clean_llm_translation_meta(
                response.choices[0].message.content.strip()
            )
            if not result:
                # Blank content with a normal finish_reason -- a transient
                # provider glitch. Retry rather than returning empty (an
                # empty translation silently deletes the paragraph
                # downstream; see BaseTranslator.llm_translate/translate).
                raise TransientLLMResponseError(
                    "LLM returned empty translation; retrying."
                )
            return result
        except openai.BadRequestError as e:
            if (
                "系统检测到输入或生成内容可能包含不安全或敏感内容，请您避免输入易产生敏感内容的提示语，感谢您的配合。"
                in e.message
            ):
                raise ContentFilterError(e.message) from e
            else:
                raise

    def update_token_count(self, response):
        try:
            if response.usage and response.usage.total_tokens:
                self.token_count.inc(response.usage.total_tokens)
            if response.usage and response.usage.prompt_tokens:
                self.prompt_token_count.inc(response.usage.prompt_tokens)
            if response.usage and response.usage.completion_tokens:
                self.completion_token_count.inc(response.usage.completion_tokens)
            # Support both response.usage.prompt_cache_hit_tokens and response.prompt_tokens_details.cached_tokens
            hit_count = 0
            if response.usage and hasattr(response.usage, "prompt_cache_hit_tokens"):
                hit_count = getattr(response.usage, "prompt_cache_hit_tokens", 0)
            if hasattr(response, "prompt_tokens_details") and getattr(
                response.prompt_tokens_details, "cached_tokens", 0
            ):
                hit_count += getattr(response.prompt_tokens_details, "cached_tokens", 0)
            if hit_count:
                self.cache_hit_prompt_token_count.inc(hit_count)
        except Exception as e:
            logger.exception("Error updating token count")

    def get_formular_placeholder(self, placeholder_id: int | str):
        return "{v" + str(placeholder_id) + "}", f"{{\\s*v\\s*{placeholder_id}\\s*}}"
        return "{{" + str(placeholder_id) + "}}"

    def get_rich_text_left_placeholder(self, placeholder_id: int | str):
        return (
            f"<style id='{placeholder_id}'>",
            f"<\\s*style\\s*id\\s*=\\s*'\\s*{placeholder_id}\\s*'\\s*>",
        )

    def get_rich_text_right_placeholder(self, placeholder_id: int | str):
        return "</style>", r"<\s*\/\s*style\s*>"


class FallbackTranslator(BaseTranslator):
    """Tries a list of translators in order (e.g. several free OpenRouter
    models, then a paid provider as the last resort), moving to the next on
    any failure or empty result.

    Each underlying translator keeps and uses its own cache (keyed by its
    own engine/model/params) -- this class deliberately has none of its own,
    so it never conflates translations produced by different models under
    one cache key, and a model that succeeded once is still cached under
    its own identity for next time.
    """

    name = "fallback"

    def __init__(self, translators: list[BaseTranslator]):
        if not translators:
            raise ValueError("FallbackTranslator needs at least one translator")
        self.translators = translators
        self.lang_in = translators[0].lang_in
        self.lang_out = translators[0].lang_out
        self.ignore_cache = False
        self.model = translators[0].model
        self.translate_call_count = 0
        self.translate_cache_call_count = 0
        self.support_llm_translate = any(
            getattr(t, "support_llm_translate", True) for t in translators
        )

    def __del__(self):
        with contextlib.suppress(Exception):
            logger.info(f"{self.name} translate call count: {self.translate_call_count}")

    def _try_chain(self, method_name: str, text, rate_limit_params: dict):
        if text is None:
            return None
        last_exc = None
        for translator in self.translators:
            try:
                result = getattr(translator, method_name)(
                    text, rate_limit_params=rate_limit_params
                )
                if result:
                    return result
                last_exc = RuntimeError(
                    f"{translator.model} returned an empty result"
                )
            except Exception as e:
                logger.warning(
                    f"Fallback chain: {translator.model} failed "
                    f"({e}), trying next translator."
                )
                last_exc = e
        raise last_exc or RuntimeError("FallbackTranslator: all translators failed")

    # Deliberately override translate()/llm_translate() themselves (not
    # do_translate()/do_llm_translate()) to bypass BaseTranslator's own
    # cache lookup/write -- see class docstring.
    def translate(self, text, ignore_cache=False, rate_limit_params: dict = None):
        self.translate_call_count += 1
        return self._try_chain("translate", text, rate_limit_params)

    def llm_translate(self, text, ignore_cache=False, rate_limit_params: dict = None):
        self.translate_call_count += 1
        return self._try_chain("llm_translate", text, rate_limit_params)

    def do_translate(self, text, rate_limit_params: dict = None):
        return self.translate(text, rate_limit_params=rate_limit_params)

    def do_llm_translate(self, text, rate_limit_params: dict = None):
        return self.llm_translate(text, rate_limit_params=rate_limit_params)

    def get_formular_placeholder(self, placeholder_id: int | str):
        return self.translators[0].get_formular_placeholder(placeholder_id)

    def get_rich_text_left_placeholder(self, placeholder_id: int | str):
        return self.translators[0].get_rich_text_left_placeholder(placeholder_id)

    def get_rich_text_right_placeholder(self, placeholder_id: int | str):
        return self.translators[0].get_rich_text_right_placeholder(placeholder_id)
