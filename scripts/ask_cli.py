"""Ask a question and get an answer based on the help docs.

Run with: uv run python -m scripts.ask_cli "my question"
"""

import sys

from swaad.rag.answer import MissingApiKeyError, answer_question
from swaad.rag.search import CollectionNotFoundError


def main() -> None:
    question = " ".join(sys.argv[1:]).strip()
    if not question:
        raise SystemExit('Usage: uv run python -m scripts.ask_cli "my question"')

    try:
        answer = answer_question(question)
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
