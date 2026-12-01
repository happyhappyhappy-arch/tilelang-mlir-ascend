"""Command-line interface for the core toolkit."""

import argparse
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

from .core import operations
from .core.history import dumps_json


def main(argv=None):
    parser = argparse.ArgumentParser(prog="tl-harness")
    commands = parser.add_subparsers(dest="command", required=True)
    verbs = {}
    for name in ("eval", "profile", "roofline", "verify", "kb"):
        verb = commands.add_parser(name, argument_default=argparse.SUPPRESS)
        verb.add_argument("--target", required=True)
        verb.add_argument("--project", metavar="SLUG")
        verb.add_argument("--run", metavar="SLUG")
        history = verb.add_mutually_exclusive_group()
        history.add_argument("--history", metavar="PATH")
        history.add_argument("--no-history", dest="history", action="store_const", const=None)
        verbs[name] = verb

    for name in ("eval", "profile"):
        verbs[name].add_argument("--fn", required=True, help="zero-argument module:callable")
    verbs["eval"].add_argument("--warmup", type=int)
    verbs["eval"].add_argument("--repeats", type=int)
    verbs["profile"].add_argument("--output-dir")

    roofline = verbs["roofline"]
    roofline.add_argument("--device", required=True)
    roofline.add_argument("--ops", type=int, required=True)
    roofline.add_argument("--bytes-moved", type=int, required=True)
    roofline.add_argument("--duration-ms", type=float, required=True)
    roofline.add_argument("--dtype")
    roofline.add_argument("--engine")

    verify = verbs["verify"]
    verify.add_argument("--actual")
    verify.add_argument("--expected")
    verify.add_argument("--rtol", type=float)
    verify.add_argument("--atol", type=float)
    verify.add_argument("--env-only", action="store_true")
    verbs["kb"].add_argument("--query")
    verbs["kb"].add_argument("--read")
    verbs["kb"].add_argument("--distill", metavar="JSON_OR_@FILE")
    verbs["kb"].add_argument("--kb-backend", metavar="SPEC")
    verbs["kb"].add_argument("--limit", type=int, metavar="N")
    commands.add_parser("mcp", help="serve MCP over stdio")

    arguments = vars(parser.parse_args(argv))
    name = arguments.pop("command")
    if name == "mcp":
        from .mcp import serve_stdio

        serve_stdio()
        return 0

    if name == "kb" and "distill" in arguments:
        try:
            raw = arguments["distill"]
            if raw.startswith("@"):
                raw = Path(raw[1:]).read_text(encoding="utf-8")
            arguments["distill"] = json.loads(raw)
            if not isinstance(arguments["distill"], dict):
                raise ValueError("distill must be an object")
        except (OSError, ValueError) as exc:
            print(dumps_json(dict(operation=name, target=arguments["target"], ok=False,
                                  result=None, error=str(exc))))
            return 1

    try:
        with redirect_stdout(sys.stderr):
            envelope = getattr(operations, f"run_{name}")(**arguments)
    except OSError as exc:
        print(f"could not write history: {exc}", file=sys.stderr)
        return 1
    print(dumps_json(envelope))
    return 0 if envelope["ok"] else 1
