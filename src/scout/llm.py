"""LLM setup: OpenRouter for both models, one repair attempt, then the fallback model (docs/06-LLM-DESIGN.md)."""

from langchain_core.exceptions import OutputParserException
from langchain_core.runnables import RunnableLambda
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from pydantic import ValidationError

from scout.config import ConfigError, Settings

OPENROUTER_URL = "https://openrouter.ai/api/v1"


def make_chat(model: str, settings: Settings):
    """Gemini models use Google's own client (it keeps Gemini 3 thought signatures); the rest use OpenRouter."""
    if model.startswith("gemini"):
        if settings.gemini_api_key is None:
            raise ConfigError("GEMINI_API_KEY is missing in .env.")
        return ChatGoogleGenerativeAI(
            model=model, google_api_key=settings.gemini_api_key.get_secret_value(),
            temperature=0, timeout=60, max_retries=2, max_output_tokens=4096,
        )  # fmt: skip
    if settings.openrouter_api_key is None:
        raise ConfigError("OPENROUTER_API_KEY is missing in .env.")
    return ChatOpenAI(
        model=model, base_url=OPENROUTER_URL, api_key=settings.openrouter_api_key,
        temperature=0, timeout=60, max_retries=2, max_tokens=4096,
    )  # fmt: skip


def call_with_repair(runnable, messages):
    """Invoke once; if the output fails validation, show the model its errors and try once more."""
    try:
        return runnable.invoke(messages)
    except (ValidationError, OutputParserException) as e:
        retry = [*messages, ("human", f"Your last answer failed validation: {e}\nReturn the full object again.")]
        return runnable.invoke(retry)


def build_llms(settings: Settings):
    main, backup = make_chat(settings.llm_model, settings), make_chat(settings.fallback_model, settings)

    def structured(schema):
        def with_repair(model):
            runnable = model.with_structured_output(schema)
            return RunnableLambda(lambda messages: call_with_repair(runnable, messages))

        return with_repair(main).with_fallbacks([with_repair(backup)])

    def fetch_llm_for(tool):
        return main.bind_tools([tool]).with_fallbacks([backup.bind_tools([tool])])

    return structured, fetch_llm_for
