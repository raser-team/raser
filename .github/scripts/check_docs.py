#!/usr/bin/env python3
"""Check documentation file links, cn/en parity, and PR docs-sync rules."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
INLINE_CODE_RE = re.compile(r"(`+)(?:(?!\1).)*?\1")
INLINE_LINK_RE = re.compile(r"(!?)\[[^\]]*\]\(([^)\r\n]+)\)")
REF_IMAGE_RE = re.compile(r"!\[([^\]]*)\](?:\[([^\]]*)\])?")
REF_DEF_RE = re.compile(r"(?m)^[ ]{0,3}\[([^\]]+)\]:[ \t]*(\S+)")
DOCS_NONE_RE = re.compile(r"(?im)^[ \t]*Docs:[ \t]*none[ \t]*\(([^()\r\n]*\S[^()\r\n]*)\)[ \t]*$")

SKIP_PREFIXES = ("http://", "https://", "mailto:", "ftp://", "#", "//")


def _strip_fenced_code(markdown: str) -> str:
    """Remove CommonMark fenced code blocks (matching fence char and length >= opening)."""
    out: list[str] = []
    fence_char = ""
    fence_len = 0
    for line in markdown.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        if not fence_char:
            match = FENCE_OPEN_RE.match(stripped)
            if match:
                marker, info = match.group(1), match.group(2)
                if marker[0] == "`" and "`" in info:
                    out.append(line)
                else:
                    fence_char = marker[0]
                    fence_len = len(marker)
            else:
                out.append(line)
        else:
            close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$")
            if close_re.match(stripped):
                fence_char = ""
                fence_len = 0
    return "".join(out)


def _strip_code(markdown: str) -> str:
    return INLINE_CODE_RE.sub("", _strip_fenced_code(markdown))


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


def _reference_image_labels(cleaned: str) -> set[str]:
    labels: set[str] = set()
    for match in REF_IMAGE_RE.finditer(cleaned):
        # Skip inline images ![alt](url) whose syntax overlaps the shortcut form.
        end = match.end()
        if match.group(2) is None and end < len(cleaned) and cleaned[end] == "(":
            continue
        label = match.group(2) if match.group(2) else match.group(1)
        normalized = " ".join(label.strip().lower().split())
        if normalized:
            labels.add(normalized)
    return labels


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
        image_ref_labels = _reference_image_labels(cleaned)

        matches: list[tuple[bool, str]] = [
            (bool(match.group(1)), match.group(2))
            for match in INLINE_LINK_RE.finditer(cleaned)
        ]
        for ref_match in REF_DEF_RE.finditer(cleaned):
            label = " ".join(ref_match.group(1).strip().lower().split())
            matches.append((label in image_ref_labels, ref_match.group(2)))

        for is_image, raw in matches:
            target = _extract_target(raw)
            if not target:
                continue
            checked += 1
            if target.startswith("/"):
                resolved = (root_resolved / target.lstrip("/")).resolve()
            else:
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
        ["git", "diff", "-z", "--name-status", diff_base, head],
        capture_output=True,
        text=True,
        check=False,
    )
    if diff.returncode != 0:
        raise SystemExit(f"git diff failed: {diff.stderr.strip()}")
    tokens = [token for token in diff.stdout.split("\0") if token]
    changed: list[str] = []
    idx = 0
    while idx < len(tokens):
        status = tokens[idx]
        idx += 1
        if status.startswith(("R", "C")):
            if idx + 1 < len(tokens):
                changed.append(tokens[idx])
                changed.append(tokens[idx + 1])
                idx += 2
        elif idx < len(tokens):
            changed.append(tokens[idx])
            idx += 1
    return changed


def _matches_expected_doc(src_path: str, docs_cn_changed: set[str], root: Path) -> tuple[bool, str]:
    """Check whether docs_cn_changed covers the AGENTS.md mirrored page for src_path."""
    parts = Path(src_path).parts[2:]  # strip src/raser
    if not parts:
        return bool(docs_cn_changed - {"docs/cn/README.md"}), "docs/cn/<page>.md"
    top = parts[0]
    if top == "cli":
        return "docs/cn/cli.md" in docs_cn_changed, "docs/cn/cli.md"
    if top in ("core", "stages", "components", "lifecycle", "supports"):
        if len(parts) >= 2:
            stem = Path(parts[1]).stem
            exact = f"docs/cn/{top}/{stem}.md"
            if (root / exact).is_file():
                return exact in docs_cn_changed, exact
            if top == "lifecycle" and stem in ("new", "status"):
                allowed = any(p.startswith("docs/cn/lifecycle/") for p in docs_cn_changed) or (
                    "docs/cn/cli.md" in docs_cn_changed
                )
                return allowed, "docs/cn/lifecycle/*.md or docs/cn/cli.md"
        allowed = any(p.startswith(f"docs/cn/{top}/") for p in docs_cn_changed)
        return allowed, f"docs/cn/{top}/*.md"
    allowed = bool(docs_cn_changed & {"docs/cn/architecture.md", "docs/cn/cli.md"})
    return allowed, "docs/cn/architecture.md or docs/cn/cli.md"


def _has_valid_docs_none(pr_body: str) -> bool:
    plain_body = _strip_fenced_code(pr_body)
    return DOCS_NONE_RE.search(plain_body) is not None


def check_pr_docs_sync(base: str, head: str, pr_body: str, root: Path) -> list[str]:
    changed = _changed_files(base, head)
    src_raser_changed = sorted({path for path in changed if path.startswith("src/raser/")})
    if not src_raser_changed:
        return []
    if _has_valid_docs_none(pr_body):
        return []

    docs_cn_changed = {path for path in changed if path.startswith("docs/cn/")}
    uncovered: list[str] = []
    for src_path in src_raser_changed:
        covered, expected = _matches_expected_doc(src_path, docs_cn_changed, root)
        if not covered:
            uncovered.append(f"{src_path} (expected {expected})")

    if not uncovered:
        return []
    listed = ", ".join(uncovered[:10])
    if len(uncovered) > 10:
        listed += f", ... (+{len(uncovered) - 10} more)"
    return [
        "PR changes src/raser/ without updating the matching docs/cn/ page or "
        "stating a standalone `Docs: none (<non-empty reason>)` line in the PR description. "
        f"Uncovered changes: {listed}"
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
        errors.extend(check_pr_docs_sync(args.base, args.head, body, args.root.resolve()))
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

    print(
        f"Docs check passed (cn/en parity OK, {checked} relative file paths verified; "
        "fragment anchors not checked)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
