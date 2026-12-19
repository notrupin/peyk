"""Rich text entity formatting & Markdown metadata helpers matching Shad Web (web.shad.ir 4.4.26)."""

from __future__ import annotations

import html
import re
from typing import Any

URL_RE = re.compile(r"(https?://[^\s<>\"']+)")
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_/.:])@([A-Za-z0-9_]{3,64})")
HASHTAG_RE = re.compile(r"(?:^|(?<=\s))#([^\s#.,!?;:()\[\]{}<>\"']+)")

# Closely follows web.shad.ir `parseMarkdown` syntax:
# ```Pre``` / ````Pre````, `Mono`, **Bold**, __Italic__, @guid(display)
_MARKDOWN_TOKEN_RE = re.compile(
    r"(^|\s)(````?)([\s\S]+?)\2(?=[\s\.,:?!;]|$)"
    r"|(^|\s)(`|\*\*|__)([^\n]+?)\5(?=[\s\.,:?!;]|$)"
    r"|@([a-zA-Z0-9]+)\s*\(([^)\n]+?)\)",
    re.MULTILINE,
)


def utf16_length(text: str) -> int:
    """Return the number of UTF-16 code units in `text` (Shad API offset unit)."""
    return len(text.encode("utf-16-le")) // 2


def _build_utf16_map(text: str) -> tuple[list[int], int]:
    """Map UTF-16 code-unit index [0..u16_len] -> nearest valid Python str index."""
    u16_to_py: list[int] = [0]
    for py_idx, ch in enumerate(text):
        units = 2 if ord(ch) > 0xFFFF else 1
        if units == 2:
            # First surrogate maps to start of codepoint, second to end
            u16_to_py.append(py_idx)
        u16_to_py.append(py_idx + 1)
    return u16_to_py, len(u16_to_py) - 1


def markdown_to_shad_metadata(text: str) -> tuple[str, dict[str, Any] | None]:
    """Convert Shad Web Markdown markers into plain text + UTF-16 `meta_data_parts`."""
    if not text or not any(c in text for c in "`_*@"):
        return text, None

    parts: list[dict[str, Any]] = []
    out_chunks: list[str] = []
    u16_cursor = 0
    last_py = 0

    for m in _MARKDOWN_TOKEN_RE.finditer(text):
        start, end = m.span()
        if start < last_py:
            continue
        if start > last_py:
            plain = text[last_py:start]
            out_chunks.append(plain)
            u16_cursor += utf16_length(plain)

        if m.group(2) is not None:
            # Preformatted block
            lead = m.group(1) or ""
            inner_raw = m.group(3)
            inner = inner_raw.strip()
            if not inner:
                seg = text[start:end]
                out_chunks.append(seg)
                u16_cursor += utf16_length(seg)
                last_py = end
                continue
            if lead:
                out_chunks.append(lead)
                u16_cursor += utf16_length(lead)
            inner_u16 = utf16_length(inner)
            parts.append(
                {
                    "type": "Pre",
                    "language": "",
                    "from_index": u16_cursor,
                    "length": inner_u16,
                }
            )
            out_chunks.append(inner)
            u16_cursor += inner_u16
        elif m.group(5) is not None:
            # `Mono`, **Bold**, __Italic__
            lead = m.group(4) or ""
            marker = m.group(5)
            inner = m.group(6).strip()
            if not inner:
                seg = text[start:end]
                out_chunks.append(seg)
                u16_cursor += utf16_length(seg)
                last_py = end
                continue
            if lead:
                out_chunks.append(lead)
                u16_cursor += utf16_length(lead)
            part_type = {"`": "Mono", "**": "Bold", "__": "Italic"}[marker]
            inner_u16 = utf16_length(inner)
            parts.append(
                {
                    "type": part_type,
                    "from_index": u16_cursor,
                    "length": inner_u16,
                }
            )
            out_chunks.append(inner)
            u16_cursor += inner_u16
        elif m.group(7) is not None:
            # @guid(display text)
            target_guid = m.group(7)
            display = m.group(8).strip() or target_guid
            disp_u16 = utf16_length(display)
            parts.append(
                {
                    "type": "MentionText",
                    "mention_text_object_guid": target_guid,
                    "mention_text_object_type": "User",
                    "from_index": u16_cursor,
                    "length": disp_u16,
                }
            )
            out_chunks.append(display)
            u16_cursor += disp_u16

        last_py = end

    if last_py < len(text):
        tail = text[last_py:]
        out_chunks.append(tail)

    cleaned = "".join(out_chunks)
    if not parts:
        return text, None
    return cleaned, {"meta_data_parts": parts}


def _extract_link_url(part: dict[str, Any]) -> str | None:
    raw = part.get("link") or part.get("link_url") or part.get("url")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if isinstance(raw, dict):
        hl = raw.get("hyperlink_data")
        if isinstance(hl, dict) and isinstance(hl.get("url"), str) and hl["url"].strip():
            return hl["url"].strip()
        if isinstance(raw.get("url"), str) and raw["url"].strip():
            return raw["url"].strip()
    return None


def _safe_href(url: str) -> str:
    clean = url.strip()
    if "://" not in clean and not clean.startswith(("shad-mention:", "shad-tag:")):
        if clean.startswith("www."):
            clean = f"https://{clean}"
    return clean


def _collect_meta_spans(
    parts: list[Any],
    u16_to_py: list[int],
    max_u16: int,
    spans: list[tuple[int, int, str, str]],
) -> None:
    for item in parts:
        if not isinstance(item, dict):
            continue
        try:
            u_start = max(0, min(max_u16, int(item.get("from_index") or 0)))
            u_len = max(0, int(item.get("length") or 0))
            u_end = max(u_start, min(max_u16, u_start + u_len))
        except (TypeError, ValueError):
            continue
        p_start = u16_to_py[u_start]
        p_end = u16_to_py[u_end]
        if p_end <= p_start:
            continue

        ptype = str(item.get("type") or "")
        if ptype == "Bold":
            spans.append((p_start, p_end, "b", ""))
        elif ptype == "Italic":
            spans.append((p_start, p_end, "i", ""))
        elif ptype in ("Mono", "Pre"):
            spans.append((p_start, p_end, "tt", ""))
        elif ptype == "MentionText":
            mguid = str(item.get("mention_text_object_guid") or "").strip()
            if mguid:
                spans.append((p_start, p_end, "a", f"shad-mention:{mguid}"))
        elif ptype == "Link":
            url = _extract_link_url(item)
            if url:
                spans.append((p_start, p_end, "a", _safe_href(url)))

        nested = item.get("nested")
        if isinstance(nested, list) and nested:
            _collect_meta_spans(nested, u16_to_py, max_u16, spans)


def _overlaps_any(start: int, end: int, intervals: list[tuple[int, int]]) -> bool:
    for a, b in intervals:
        if start < b and end > a:
            return True
    return False


def render_rich_text_markup(
    text: str,
    metadata: dict[str, Any] | None = None,
) -> str:
    """Render Shad message `text` + `metadata.meta_data_parts` into balanced Pango XML markup."""
    if not text:
        return ""

    spans: list[tuple[int, int, str, str]] = []  # (start, end, tag, href)
    if isinstance(metadata, dict):
        raw_parts = metadata.get("meta_data_parts")
        if isinstance(raw_parts, list) and raw_parts:
            u16_to_py, max_u16 = _build_utf16_map(text)
            _collect_meta_spans(raw_parts, u16_to_py, max_u16, spans)

    # Track explicit link/mention intervals so inline regex never creates conflicting nested anchors
    explicit_links: list[tuple[int, int]] = [
        (s, e) for s, e, tag, _href in spans if tag == "a"
    ]
    explicit_code: list[tuple[int, int]] = [
        (s, e) for s, e, tag, _href in spans if tag == "tt"
    ]

    for m in URL_RE.finditer(text):
        s, e = m.span()
        if not _overlaps_any(s, e, explicit_links):
            url = m.group(1)
            spans.append((s, e, "a", url))
            explicit_links.append((s, e))

    for m in MENTION_RE.finditer(text):
        s, e = m.span()
        if not _overlaps_any(s, e, explicit_links) and not _overlaps_any(s, e, explicit_code):
            uname = m.group(1)
            spans.append((s, e, "a", f"shad-mention:@{uname}"))
            explicit_links.append((s, e))

    for m in HASHTAG_RE.finditer(text):
        s, e = m.span()
        if not _overlaps_any(s, e, explicit_links) and not _overlaps_any(s, e, explicit_code):
            tag_val = m.group(1)
            spans.append((s, e, "a", f"shad-tag:{tag_val}"))
            explicit_links.append((s, e))

    if not spans:
        return html.escape(text)

    # Sweep-line segmentation guarantees 100% valid, non-crossing Pango XML tags
    cuts: set[int] = {0, len(text)}
    for s, e, _tag, _href in spans:
        cuts.add(s)
        cuts.add(e)
    ordered_cuts = sorted(cuts)

    out: list[str] = []
    for idx in range(len(ordered_cuts) - 1):
        a = ordered_cuts[idx]
        b = ordered_cuts[idx + 1]
        if b <= a:
            continue
        seg = html.escape(text[a:b])
        bold = False
        italic = False
        mono = False
        href: str | None = None
        for s, e, tag, h in spans:
            if s <= a and e >= b:
                if tag == "b":
                    bold = True
                elif tag == "i":
                    italic = True
                elif tag == "tt":
                    mono = True
                elif tag == "a" and href is None:
                    href = h
        if mono:
            seg = f"<tt>{seg}</tt>"
        if italic:
            seg = f"<i>{seg}</i>"
        if bold:
            seg = f"<b>{seg}</b>"
        if href is not None:
            seg = f'<a href="{html.escape(href, quote=True)}">{seg}</a>'
        out.append(seg)

    return "".join(out)
