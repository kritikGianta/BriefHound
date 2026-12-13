"""Health check for external dependencies: python -m briefhound.diagnostics"""

import sys
import time

from langchain_core.messages import HumanMessage
from pydantic import BaseModel

from briefhound.config import get_settings
from briefhound.llm import LLMRouter, LLMUnavailableError, build_named_model
from briefhound.logging_setup import configure_logging


class _Ping(BaseModel):
    reply: str


def check_llms() -> bool:
    settings = get_settings()
    healthy = False
    for spec in settings.llm_models:
        named = build_named_model(spec, settings)
        if named is None:
            print(f"  [skip] {spec}: no API key")
            continue
        router = LLMRouter([named], attempts_per_model=1)
        started = time.perf_counter()
        try:
            result = router.structured(_Ping, [HumanMessage("Set reply to the word pong.")])
            elapsed = time.perf_counter() - started
            print(f"  [ok]   {spec}: structured output in {elapsed:.1f}s ({result.value.reply!r})")
            healthy = True
        except LLMUnavailableError as exc:
            print(f"  [fail] {spec}: {exc.failures[-1]}")
    return healthy


def main() -> int:
    settings = get_settings()
    configure_logging("ERROR")
    print(f"LLM chain: {' -> '.join(settings.llm_models)}")
    llm_ok = check_llms()
    print("LLM status:", "OK" if llm_ok else "NO WORKING MODEL")
    return 0 if llm_ok else 1


if __name__ == "__main__":
    sys.exit(main())
