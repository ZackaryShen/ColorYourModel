"""Use a configured Pi vision provider to review a prior CYM preview in a bounded MCP session."""

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from cym_preview import unique_fields
from cym_visual_review import explore


def _backend(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9._:/-]{0,190}", value
    ):
        raise ValueError("Expected an explicit provider/model ID")
    return value.split("/", 1)


def _assistant(events, provider, model):
    """Only consume a completed reply from the requested backend, never tool text as a command."""
    messages = []
    for line in events.splitlines():
        if not line.strip():
            continue
        item = json.loads(line, object_pairs_hook=unique_fields)
        kind = item.get("type")
        if kind in ("tool_execution_start", "tool_execution_end"):
            raise ValueError("Pi tools must be disabled")
        if kind in ("message_start", "message_update"):
            update = item.get("assistantMessageEvent")
            partial = update.get("partial") if isinstance(update, dict) else None
            for message in (item.get("message"), partial):
                if not isinstance(message, dict) or message.get("role") != "assistant":
                    continue
                for field, expected in (("provider", provider), ("model", model)):
                    value = message.get(field)
                    if isinstance(value, str) and value.strip() and value != expected:
                        raise ValueError("Pi switched providers or models")
        if kind == "message_end" and item.get("message", {}).get("role") == "assistant":
            messages.append(item["message"])
    if len(messages) != 1 or messages[0].get("stopReason") != "stop":
        raise ValueError("Expected a single complete Pi reply")
    message = messages[0]
    if message.get("provider") != provider or message.get("model") != model:
        raise ValueError("Pi switched providers or models")
    content = message.get("content")
    if not isinstance(content, list) or any(
        block.get("type") not in ("thinking", "text") for block in content
    ):
        raise ValueError("Unexpected assistant content")
    responses = [b["text"] for b in content if b["type"] == "text"]
    if len(responses) != 1 or not isinstance(responses[0], str):
        raise ValueError("Expected one assistant text block")
    return responses[0]


def pi_reviewer(backend, *, timeout=180):
    provider, model = _backend(backend)
    executable = shutil.which("pi")
    if not executable:
        raise ValueError("Install and configure Pi before starting the vision review")
    if type(timeout) is not int or not 1 <= timeout <= 900:
        raise ValueError("Choose 1 to 900 seconds per request")
    saved = Path(os.environ.get("PI_CODING_AGENT_DIR", Path.home() / ".pi/agent")).expanduser()

    def decide(prompt, card):
        with TemporaryDirectory(prefix="cym-vision-") as work:
            root = Path(work)
            config = root / "profile"
            config.mkdir(mode=0o700)
            # Keep keys out of the review evidence and out of model context.
            for filename in ("models.json", "auth.json"):
                source = saved / filename
                if source.is_file():
                    (config / filename).symlink_to(source.resolve())
            settings = {"retry": {"enabled": False, "maxRetries": 0, "provider": {"maxRetries": 0}}}
            (config / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
            (root / "card.jpg").write_bytes(card)
            env = {**os.environ, "PI_OFFLINE": "1", "PI_CODING_AGENT_DIR": str(config), "TMPDIR": str(config)}
            args = [
                executable,
                "--mode",
                "json",
                "--offline",
                "--provider",
                provider,
                "--model",
                model,
                "--no-session",
                "--no-context-files",
                "--no-tools",
                "--no-extensions",
                "--no-mcp",
                "--no-skills",
                "--no-prompt-templates",
                "--thinking",
                "off",
                "--system-prompt",
                "You are a visual reviewer. Follow the user format.",
                "-p",
                "@card.jpg",
                prompt,
            ]
            try:
                result = subprocess.run(
                    args,
                    check=False,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    stdin=subprocess.DEVNULL,
                    env=env,
                    cwd=root,
                )
            except subprocess.TimeoutExpired:
                raise RuntimeError("Pi vision request timed out") from None
            if result.returncode:
                raise RuntimeError(f"Pi vision request failed (exit {result.returncode})")
            try:
                return _assistant(result.stdout, provider, model)
            except (TypeError, KeyError, ValueError, AttributeError, RecursionError):
                raise RuntimeError(
                    "No completed text reply from the selected Pi provider and model"
                ) from None

    return decide


def main():
    cli = argparse.ArgumentParser(
        description=__doc__,
        epilog="Sends rendered views, part names and candidate summaries to the configured provider. Never sends the source mesh, ground truth or other files.",
    )
    cli.add_argument("mesh", type=Path)
    cli.add_argument("prior", type=Path)
    cli.add_argument(
        "output",
        type=Path,
        help="New local evidence folder. Use preview.json only when verified.json exists.",
    )
    cli.add_argument(
        "--model", required=True, help="Exact provider/model configured in Pi"
    )
    modes = cli.add_mutually_exclusive_group()
    modes.add_argument(
        "--local",
        action="store_true",
        help="Inspect local surface details on a verified structural preview",
    )
    modes.add_argument(
        "--fusion-peer",
        type=Path,
        metavar="PREVIEW",
        help="Review a geometry vote against the current ungrouped named prior",
    )
    cli.add_argument(
        "--turns",
        type=int,
        help="Maximum vision requests including retries (2 to 32, default 12 or 18 for local/fusion)",
    )
    cli.add_argument(
        "--timeout", type=int, default=180, help="Per-request timeout in seconds"
    )
    options = cli.parse_args()
    try:
        decide = pi_reviewer(options.model, timeout=options.timeout)
        review, turns = explore, 12
        inputs = (options.mesh, options.prior)
        if options.local:
            from cym_local_vision import explore_local

            review, turns = explore_local, 18
        elif options.fusion_peer is not None:
            from cym_fusion_vision import explore_fusion

            review, turns = explore_fusion, 18
            inputs += (options.fusion_peer,)
        result = asyncio.run(
            review(
                *inputs,
                options.output,
                options.model,
                decide,
                turns=turns if options.turns is None else options.turns,
            )
        )
    except (OSError, ValueError, RuntimeError) as error:
        cli.exit(2, f"{cli.prog}: {error}\n")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
