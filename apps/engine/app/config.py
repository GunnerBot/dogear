"""Environment-driven configuration.

All settings come from the process environment (or a local ``.env`` for
development). No secret is ever hardcoded: the OpenAI API key is only read
from the environment and handed to LiteLLM, which PageIndex uses under the
hood.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
  """Service configuration.

  Attributes mirror the PageIndex ``config.yaml`` knobs that we expose so the
  engine can be tuned per-deployment without code changes.
  """

  model_config = SettingsConfigDict(
      env_prefix="DOGEAR_", env_file=".env", extra="ignore"
  )

  # LiteLLM model string. Defaults to OpenAI gpt-5-mini; any LiteLLM model
  # string works (e.g. "gemini/gemini-1.5-pro" to route through Google). See
  # https://docs.litellm.ai/docs/providers
  model: str = "gpt-5-mini"

  # Model used for the retrieval reasoning step (the main answer); falls back to
  # ``model``. This is the slow, reasoning-model call - the one step that genuinely
  # needs it.
  retrieve_model: str = "gpt-5-mini"

  # Fast auxiliary model for the mechanical retrieve sub-steps - document routing
  # and follow-up question generation - which don't need the reasoning model.
  # Splitting these off ``retrieve_model`` cuts a typical retrieve ~3x (one slow
  # answer call instead of three slow calls).
  retrieve_aux_model: str = "gpt-4o-mini"

  # PageIndex tree-building knobs (defaults match PageIndex's config.yaml).
  toc_check_page_num: int = Field(default=20, gt=0)
  max_page_num_each_node: int = Field(default=10, gt=0)
  max_token_num_each_node: int = Field(default=20000, gt=0)

  # Wall-clock ceilings (seconds) for the external ingest converters, so a
  # pathological Word doc or scan can never hang the request. Word conversion
  # (LibreOffice) and text-layer detection (pdftotext) share the first knob;
  # OCR (ocrmypdf/Tesseract) is slower and gets its own.
  convert_timeout_sec: int = Field(default=120, gt=0)
  ocr_timeout_sec: int = Field(default=300, gt=0)

  # Retrieve-path LLM hardening (the QPS-critical, network-I/O-bound path).
  # ``llm_timeout_sec`` bounds each retrieve completion (and the wait for a
  # concurrency slot) so a stuck OpenAI socket can never pin a worker. It is
  # deliberately high: the answer step uses a reasoning model (gpt-5-mini) that
  # routinely takes 30-90s over a real document, so this must bound a genuinely
  # stuck call, not a normal slow one - too low and live answers 504 with
  # nothing. The retrieve path wraps the whole litellm call (retries included)
  # in one ``asyncio.wait_for(timeout=llm_timeout_sec)``, so this is the total
  # bound regardless of ``llm_max_retries``. ``llm_max_retries`` caps litellm's
  # own transient-error retries (with backoff, inside that budget);
  # ``retrieve_max_concurrency`` caps in-flight retrieve LLM calls - generous
  # because the path is I/O-bound, but present so a burst bounds load (503 when
  # the slot wait is exhausted) instead of unbounded-queueing.
  llm_timeout_sec: int = Field(default=120, gt=0)
  llm_max_retries: int = Field(default=2, ge=0)
  retrieve_max_concurrency: int = Field(default=256, gt=0)

  # Cap on concurrent /index subprocess work (LibreOffice/OCR/pdftotext). These
  # run on the anyio threadpool (sync handler), so this bounds how many heavy
  # conversions pin cores/threads at once and keeps them from starving the pool
  # the async /health + /retrieve never touch. Small because each is CPU-heavy.
  index_max_concurrency: int = Field(default=4, gt=0)

  # OpenAI credential. LiteLLM reads OPENAI_API_KEY directly from the
  # environment; this field lets the app report whether a key is present
  # without ever logging its value. It is NOT prefixed with DOGEAR_.
  openai_api_key: str = Field(default="", validation_alias="OPENAI_API_KEY")


@lru_cache
def get_settings() -> Settings:
  """Return a cached Settings instance."""
  return Settings()
