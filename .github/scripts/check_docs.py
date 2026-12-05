#!/usr/bin/env python3
"""Check documentation links, cn/en page parity, and PR docs-sync rules."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

FENCED_CODE_RE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,}).*?^[ \t]*\1[ \t]*$")
INLINE_CODE_RE = re.compile(r"(`+)(?:(?!\1).)*?\1")
INLINE_LINK_RE = re.compile(r"(!?)\[[^\]]*\]\(([^)\r\n]+)\)")
REF_DEF_RE = re.compile(r"(?m)^[ \t]{0,3}\[[^\]]+\]:[ \t]*(\S+)")
DOCS_NONE_RE = re.compile(r"(?im)^\s*Docs:\s*none\s*\([^()\r\n]+\)")

SKIP_PREFIXES = ("http://", "https://", "mailto:", "ftp://", "#")


def _strip_code(markdown: str) -> str:
    without_fences = FENCED_CODE_RE.sub("", markdown)
    return INLINE_CODE_RE.sub("", without_fences)


def _extract_target(raw: str) -> str:
    target = raw.strip()
    if target.startswith("<") and ">" in target:
        target = target[1 : target.index(">")].strip()
    else:
        target = target.split()[0] if target else ""
    if not target or target.startswith(SKIP_PREFIXES):
        return ""
    path_part = target.split("#", 1)[0].split("?", 1)[0]
    return unquote(path_part)


def _collect_markdown_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for top in (root / "README.md", root / "docs" / "README.md"):
        if top.is_file():
            files.append(top)
    for sub in ("cn", "en", "third-party"):
        folder = root / "docs" / sub
        if folder.is_dir():
            files.extend(sorted(folder.rglob("*.md")))
    return files


def check_cn_en_parity(root: Path) -> list[str]:
    cn_root = root / "docs" / "cn"
    en_root = root / "docs" / "en"
    cn_files = {p.relative_to(cn_root).as_posix() for p in cn_root.rglob("*") if p.is_file()}
    en_files = {p.relative_to(en_root).as_posix() for p in en_root.rglob("*") if p.is_file()}

    errors: list[str] = []
    for missing in sorted(cn_files - en_files):
        errors.append(f"cn/en parity: missing docs/en/{missing} (present in docs/cn/)")
    for missing in sorted(en_files - cn_files):
        errors.append(f"cn/en parity: missing docs/cn/{missing} (present in docs/en/)")
    return errors


def check_links(root: Path) -> tuple[list[str], int]:
    root_resolved = root.resolve()
    images_dir = root_resolved / "docs" / "images"
    images_present = images_dir.is_dir()

    errors: list[str] = []
    checked = 0
    lang_images: dict[str, dict[str, set[str]]] = {"cn": {}, "en": {}}

    for md in _collect_markdown_files(root_resolved):
        rel_md = md.relative_to(root_resolved).as_posix()
        cleaned = _strip_code(md.read_text(encoding="utf-8"))

        matches: list[tuple[bool, str]] = [
            (bool(match.group(1)), match.group(2))
            for match in INLINE_LINK_RE.finditer(cleaned)
        ]
        matches.extend((False, match.group(1)) for match in REF_DEF_RE.finditer(cleaned))

        for is_image, raw in matches:
            target = _extract_target(raw)
            if not target:
                continue
            checked += 1
            resolved = (md.parent / target).resolve()
            if not resolved.is_relative_to(root_resolved):
                errors.append(f"broken link in {rel_md}: {target} escapes repository root")
                continue
            rel_target = resolved.relative_to(root_resolved).as_posix()

            if is_image and rel_target.startswith("docs/images/"):
                parts = Path(rel_target).parts
                if len(parts) < 4:
                    errors.append(
                        f"malformed figure link in {rel_md}: {target} -> {rel_target} "
                        "(expected docs/images/<stage>/<file>)"
                    )
                elif images_present and not resolved.is_file():
                    errors.append(f"missing figure in {rel_md}: {target} -> {rel_target}")

                if rel_md.startswith("docs/cn/"):
                    page = rel_md[len("docs/cn/") :]
                    lang_images["cn"].setdefault(page, set()).add(rel_target)
                elif rel_md.startswith("docs/en/"):
                    page = rel_md[len("docs/en/") :]
                    lang_images["en"].setdefault(page, set()).add(rel_target)
                continue

            if not resolved.exists():
                errors.append(f"broken link in {rel_md}: {target} -> {rel_target}")

    for page in sorted(set(lang_images["cn"]) | set(lang_images["en"])):
        cn_set = lang_images["cn"].get(page, set())
        en_set = lang_images["en"].get(page, set())
        if cn_set != en_set:
            only_cn = sorted(cn_set - en_set)
            only_en = sorted(en_set - cn_set)
            errors.append(
                f"figure link mismatch on {page}: only in cn={only_cn}, only in en={only_en}"
            )

    return errors, checked


def _changed_files(base: str, head: str) -> list[str]:
    merge_base = subprocess.run(
        ["git", "merge-base", base, head],
        capture_output=True,
        text=True,
        check=False,
    )
    diff_base = merge_base.stdout.strip() if merge_base.returncode == 0 else base
    diff = subprocess.run(
        ["git", "diff", "--name-only", diff_base, head],
        capture_output=True,
        text=True,
        check=False,
    )
    if diff.returncode != 0:
        raise SystemExit(f"git diff failed: {diff.stderr.strip()}")
    return [line.strip() for line in diff.stdout.splitlines() if line.strip()]


def check_pr_docs_sync(base: str, head: str, pr_body: str) -> list[str]:
    changed = _changed_files(base, head)
    src_raser_changed = [path for path in changed if path.startswith("src/raser/")]
    if not src_raser_changed:
        return []
    docs_cn_changed = [path for path in changed if path.startswith("docs/cn/")]
    if docs_cn_changed or DOCS_NONE_RE.search(pr_body):
        return []
    listed = ", ".join(src_raser_changed[:10])
    if len(src_raser_changed) > 10:
        listed += f", ... (+{len(src_raser_changed) - 10} more)"
    return [
        "PR changes src/raser/ without updating docs/cn/ or stating "
        "`Docs: none (<reason>)` in the PR description. "
        f"Changed src/raser/ files: {listed}"
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--pr-sync-only", action="store_true")
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--pr-body", default=None)
    args = parser.parse_args(argv)

    errors: list[str] = []
    if args.pr_sync_only:
        if not args.base:
            raise SystemExit("--pr-sync-only requires --base <sha>")
        body = os.environ.get("PR_BODY", "") if args.pr_body is None else args.pr_body
        errors.extend(check_pr_docs_sync(args.base, args.head, body))
        if errors:
            for error in errors:
                print(f"ERROR: {error}", file=sys.stderr)
            return 1
        print("PR docs-sync check passed.")
        return 0

    errors.extend(check_cn_en_parity(args.root))
    link_errors, checked = check_links(args.root)
    errors.extend(link_errors)

    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        print(f"Docs check failed with {len(errors)} error(s).", file=sys.stderr)
        return 1

    print(f"Docs check passed (cn/en parity OK, {checked} relative links verified).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
