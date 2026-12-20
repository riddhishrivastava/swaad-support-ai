"""Ask a question and get an answer based on the help docs.

Run with: uv run python -m scripts.ask_cli "my question" [--service food]
"""

import sys

from scripts.cli_args import USAGE_SERVICE, split_service_flag
from swaad.rag.answer import MissingApiKeyError, answer_question
from swaad.rag.search import CollectionNotFoundError


def main() -> None:
    try:
        service, question = split_service_flag(sys.argv[1:])
    except ValueError as exc:
        raise SystemExit(str(exc))
    if not question:
        raise SystemExit(
            f'Usage: uv run python -m scripts.ask_cli "my question" [{USAGE_SERVICE}]'
        )

    try:
        answer = answer_question(question, service=service)
    except MissingApiKeyError as exc:
        raise SystemExit(f"{exc}. Add it to .env (see .env.example).")
    except CollectionNotFoundError:
        raise SystemExit(
            "No index found. Run this first: uv run python -m scripts.ingest_docs"
        )
    except Exception as exc:  # API errors, rate limits, network problems
        # Only the class name: the message could contain request details.
        raise SystemExit(
            f"The Gemini API call failed ({type(exc).__name__}). "
            "Wait a minute and retry, or check GOOGLE_API_KEY and LLM_MODEL."
        )

    print(answer.text)
    if answer.sources:
        print()
        print("Sources:")
        for source in answer.sources:
            print(f"  - {source}")


if __name__ == "__main__":
    main()
