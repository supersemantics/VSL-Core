"""python -m vsl_core.spec: start, check and explain a governance spec.

    python -m vsl_core.spec new [DIR]        write vsl-governance.yaml + its schema into DIR
    python -m vsl_core.spec check FILE       list what is missing, inconsistent or unsafe
    python -m vsl_core.spec explain TOPIC    explain a construct, DC-.. or SO-.. code
    python -m vsl_core.spec schema           print the JSON Schema
    python -m vsl_core.spec skill [DIR]      write SKILL.md for an AI assistant into DIR
    python -m vsl_core.spec generate FILE --target python|typescript|deno --out DIR [--check]
                                             gates + acceptance tests from the spec
    python -m vsl_core.spec pack TOOL [DIR]  instructions for rovo, copilot, chatgpt, replit,
                                             lovable, base44, agents, or the github CI workflow
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import check_spec, explain, load_spec, pack_files, pack_names, schema, skill_text, template_text
from .generate import TARGETS, generate

TEMPLATE_NAME = "vsl-governance.yaml"
SCHEMA_NAME = "vsl-governance.schema.json"


def _write(path: Path, text: str, force: bool) -> bool:
    if path.exists() and not force:
        print(f"exists, left as is: {path} (use --force to overwrite)", file=sys.stderr)
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(f"wrote {path}")
    return True


def _generate(args) -> int:
    data = load_spec(args.file)
    blocking = [f for f in check_spec(data) if f.level in ("error", "todo")]
    if blocking:
        for f in blocking:
            print(f, file=sys.stderr)
        print("\nThe spec is not complete: generate refuses until check reports no errors or TODOs.", file=sys.stderr)
        return 1
    out = Path(args.out)
    problems = 0
    import_ext = None if args.import_ext == "none" else args.import_ext
    try:
        files = generate(data, args.target, import_ext=import_ext, test_runner=args.test_runner)
    except ValueError as exc:
        print(f"Cannot generate: {exc}", file=sys.stderr)
        return 1
    for f in files:
        path = Path(f.path[len("@root/"):]) if f.path.startswith("@root/") else out / f.path
        if f.owned_by_generator:
            current = path.read_text(encoding="utf-8") if path.exists() else None
            if args.check:
                if current != f.content:
                    print(f"stale: {path} does not match the spec (regenerate; never edit it by hand)")
                    problems += 1
            elif current != f.content:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f.content, encoding="utf-8", newline="\n")
                print(f"wrote {path}")
            else:
                print(f"unchanged {path}")
            continue
        # A stub: the one file people write. Create it once; afterwards only
        # report rule functions the spec names that it does not define.
        if not path.exists():
            if args.check:
                print(f"missing: {path} (the rule functions the spec names)")
                problems += 1
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f.content, encoding="utf-8", newline="\n")
                print(f"wrote {path} (implement each function; this file is yours)")
            continue
        text = path.read_text(encoding="utf-8")
        for fn in re.findall(r"(?:async def|export async function) (\w+)\(", f.content):
            if not re.search(rf"(?:def|function|const|let)\s+{fn}\b", text):
                print(f"missing: {fn} in {path}: the spec names it as a rule or monitor")
                problems += 1
    if args.check:
        print("generated files match the spec" if not problems else f"\n{problems} problem(s)")
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m vsl_core.spec", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p_new = sub.add_parser("new", help="write the template and its schema")
    p_new.add_argument("dir", nargs="?", default=".")
    p_new.add_argument("--force", action="store_true")
    p_check = sub.add_parser("check", help="check a filled spec")
    p_check.add_argument("file")
    p_check.add_argument("--json", action="store_true", help="print findings as JSON")
    p_explain = sub.add_parser("explain", help="explain a construct or catalog code")
    p_explain.add_argument("topic")
    sub.add_parser("schema", help="print the JSON Schema")
    p_skill = sub.add_parser("skill", help="write SKILL.md for an AI assistant")
    p_skill.add_argument("dir", nargs="?", default=".claude/skills/vsl-governance-spec")
    p_skill.add_argument("--force", action="store_true")
    p_gen = sub.add_parser("generate", help="generate gates and tests from a checked spec")
    p_gen.add_argument("file")
    p_gen.add_argument("--target", choices=TARGETS, required=True)
    p_gen.add_argument("--out", default="governance")
    p_gen.add_argument("--import-ext", choices=["none", ".js", ".ts"], default="none",
                       help="typescript: extension on relative imports (none for bundlers/tsx, .js for tsc ESM, "
                            ".ts for Node's TypeScript support); deno always uses .ts")
    p_gen.add_argument("--test-runner", choices=["vitest", "node"], default="vitest",
                       help="typescript: the runner the generated tests use (node = node:test)")
    p_gen.add_argument("--check", action="store_true",
                       help="write nothing; exit 1 if the generated files differ from the spec (for CI)")
    p_pack = sub.add_parser("pack", help="write the instructions for an AI tool: " + ", ".join(pack_names()))
    p_pack.add_argument("tool", choices=pack_names())
    p_pack.add_argument("dir", nargs="?", default=".")
    p_pack.add_argument("--spec", default="vsl-governance.yaml", help="the spec's path in the project")
    p_pack.add_argument("--target", choices=TARGETS)
    p_pack.add_argument("--out", help="where the generated files live in the project")
    p_pack.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "new":
        out = Path(args.dir)
        _write(out / TEMPLATE_NAME, template_text(), args.force)
        _write(out / SCHEMA_NAME, json.dumps(schema(), indent=2, ensure_ascii=False) + "\n", args.force)
        print("Next: fill it in, then: python -m vsl_core.spec check " + str(out / TEMPLATE_NAME))
        return 0
    if args.command == "check":
        findings = check_spec(args.file)
        if args.json:
            print(json.dumps([f.__dict__ for f in findings], indent=2))
        else:
            for f in findings:
                print(f)
            counts = {lvl: sum(f.level == lvl for f in findings) for lvl in ("error", "todo", "warning")}
            print(f"\n{counts['error']} error(s), {counts['todo']} todo, {counts['warning']} warning(s).")
            if not counts["error"] and not counts["todo"]:
                print("Complete and consistent: build_spec() will accept it.")
        return 1 if any(f.level in ("error", "todo") for f in findings) else 0
    if args.command == "explain":
        try:
            print(explain(args.topic))
        except KeyError as exc:
            print(exc.args[0], file=sys.stderr)
            return 2
        return 0
    if args.command == "schema":
        print(json.dumps(schema(), indent=2, ensure_ascii=False))
        return 0
    if args.command == "skill":
        _write(Path(args.dir) / "SKILL.md", skill_text(), args.force)
        return 0
    if args.command == "generate":
        return _generate(args)
    if args.command == "pack":
        for rel, text in pack_files(args.tool, spec_file=args.spec, target=args.target, out_dir=args.out):
            _write(Path(args.dir) / rel, text, args.force)
        return 0
    return 2  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main())
