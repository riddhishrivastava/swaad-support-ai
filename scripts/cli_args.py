"""Read the optional --service flag shared by ask_cli and search_cli."""

from swaad.rag.constants import VALID_SERVICES

USAGE_SERVICE = "--service " + "|".join(sorted(VALID_SERVICES))


def split_service_flag(args: list[str]) -> tuple[str | None, str]:
    """Return (service, question) from the command-line words.

    Accepts `--service food` or `--service=food`, anywhere in the words.
    Raises ValueError for a missing or unknown value.
    """
    service: str | None = None
    words: list[str] = []
    i = 0
    while i < len(args):
        word = args[i]
        if word == "--service":
            if i + 1 >= len(args):
                raise ValueError(f"--service needs a value ({USAGE_SERVICE})")
            service = args[i + 1]
            i += 2  # skip the value too
            continue
        if word.startswith("--service="):
            service = word.split("=", 1)[1]
        else:
            words.append(word)
        i += 1
    if service is not None and service not in VALID_SERVICES:
        raise ValueError(f"Unknown service '{service}'. Use one of: {USAGE_SERVICE}")
    return service, " ".join(words).strip()
