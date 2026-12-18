from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import time
import traceback
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import Interpreter, LunFunction

IS_COMPONENTS_V2 = 1 << 15  # Discord API v10 flag for Components V2
EPHEMERAL_FLAG = 1 << 6
SUPPRESS_EMBEDS_FLAG = 1 << 2
SUPPRESS_NOTIFICATIONS_FLAG = 1 << 12

# Discord API limits
MAX_V2_COMPONENTS = 40
MAX_TEXT_DISPLAY_CHARS = 4000
MAX_ACTION_ROW_BUTTONS = 5
MAX_CLASSIC_ACTION_ROWS = 5
MAX_SELECT_OPTIONS = 25
MAX_GALLERY_ITEMS = 10
MAX_BUTTON_LABEL_LEN = 80
MAX_CUSTOM_ID_LEN = 100
MAX_INLINE_CALLBACKS = 2000
MAX_MODAL_COMPONENTS = 5
MAX_AUTOCOMPLETE_CHOICES = 25

BUTTON_STYLES = {
    "primary": 1,
    "blurple": 1,
    "secondary": 2,
    "gray": 2,
    "grey": 2,
    "success": 3,
    "green": 3,
    "danger": 4,
    "red": 4,
    "link": 5,
    "premium": 6,
}

SEPARATOR_SPACING = {
    "small": 1,
    "large": 2,
}

CHANNEL_TYPES = {
    "text": 0,
    "dm": 1,
    "voice": 2,
    "group_dm": 3,
    "category": 4,
    "announcement": 5,
    "news": 5,
    "news_thread": 10,
    "public_thread": 11,
    "private_thread": 12,
    "stage": 13,
    "directory": 14,
    "forum": 15,
    "media": 16,
}

EMBED_PRESETS = {
    "info": 0x5865F2,
    "blurple": 0x5865F2,
    "success": 0x57F287,
    "green": 0x57F287,
    "warning": 0xFEE75C,
    "warn": 0xFEE75C,
    "error": 0xED4245,
    "danger": 0xED4245,
    "dark": 0x2B2D31,
    "neutral": 0x99AAB5,
    "premium": 0xEB459E,
    "pink": 0xEB459E,
}

_EVENT_NAME_MAP = {
    "ready": "on_ready",
    "message": "on_message",
    "message_edit": "on_message_edit",
    "message_delete": "on_message_delete",
    "member_join": "on_member_join",
    "member_remove": "on_member_remove",
    "member_update": "on_member_update",
    "reaction_add": "on_raw_reaction_add",
    "reaction_remove": "on_raw_reaction_remove",
    "voice_state_update": "on_voice_state_update",
    "thread_create": "on_thread_create",
    "thread_update": "on_thread_update",
    "thread_delete": "on_thread_delete",
    "channel_create": "on_guild_channel_create",
    "channel_delete": "on_guild_channel_delete",
    "channel_update": "on_guild_channel_update",
    "role_create": "on_guild_role_create",
    "role_delete": "on_guild_role_delete",
    "role_update": "on_guild_role_update",
    "guild_join": "on_guild_join",
    "guild_remove": "on_guild_remove",
    "poll_vote_add": "on_raw_poll_vote_add",
    "poll_vote_remove": "on_raw_poll_vote_remove",
    "automod_action": "on_automod_action",
    "scheduled_event_create": "on_scheduled_event_create",
    "scheduled_event_delete": "on_scheduled_event_delete",
    "entitlement_create": "on_entitlement_create",
    "entitlement_update": "on_entitlement_update",
    "entitlement_delete": "on_entitlement_delete",
}

_CUSTOM_EMOJI_RE = re.compile(r"^<(a?):([a-zA-Z0-9_]{2,32}):([0-9]{17,22})>$")
_KEYCAP_EMOJI_RE = re.compile(r"^[#*0-9]\ufe0f?\u20e3$")
_DISCORD_CMD_NAME_RE = re.compile(r"^[-_\w]{1,32}$")
_MARKDOWN_ESCAPE_RE = re.compile(r"([\\*_~`|>#-])")

_EMOJI_RANGES = (
    (0x1F000, 0x1FAFF),
    (0x2600, 0x27BF),
    (0x2300, 0x23FF),
    (0x25AA, 0x25FF),
    (0x2B00, 0x2BFF),
    (0x2194, 0x21AA),
    (0x2934, 0x2935),
)
_EMOJI_SINGLETONS = frozenset({
    0x00A9, 0x00AE, 0x203C, 0x2049, 0x2122, 0x2139,
    0x24C2, 0x3030, 0x303D, 0x3297, 0x3299,
})


def _parse_color(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("", "none", "null", "transparent"):
            return None
        if lowered in EMBED_PRESETS:
            return EMBED_PRESETS[lowered]
        s = lowered.lstrip("#")
        if s.startswith("0x"):
            s = s[2:]
        color = int(s, 16)
    elif isinstance(value, int):
        color = value
    else:
        raise ValueError(f"Unsupported color value: {value!r}")

    if not (0 <= color <= 0xFFFFFF):
        raise ValueError(f"Color out of range (0x000000 - 0xFFFFFF): {value!r}")
    return color


def _parse_iso_datetime(value: str | int | float | datetime) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    s = str(value).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _is_valid_unicode_emoji(text: str) -> bool:
    if _KEYCAP_EMOJI_RE.match(text):
        return True
    if any(ch.isascii() and (ch.isalnum() or ch.isspace()) for ch in text):
        return False

    base_chars: list[int] = []
    has_black_flag = False
    for ch in text:
        cp = ord(ch)
        if cp == 0x1F3F4:
            has_black_flag = True
        if cp in (0xFE0E, 0xFE0F, 0x200D) or (0x1F3FB <= cp <= 0x1F3FF):
            continue
        if has_black_flag and (0xE0020 <= cp <= 0xE007F):
            continue
        base_chars.append(cp)

    if not base_chars:
        return False
    return all(any(lo <= cp <= hi for lo, hi in _EMOJI_RANGES) or cp in _EMOJI_SINGLETONS for cp in base_chars)


def _parse_emoji(value: Any, *, warn: bool = True) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, dict):
        return dict(value)
    s = str(value).strip()
    if not s:
        return None
    m = _CUSTOM_EMOJI_RE.match(s)
    if m:
        return {"animated": bool(m.group(1)), "name": m.group(2), "id": m.group(3)}
    if _is_valid_unicode_emoji(s):
        return {"name": s}
    if warn:
        print(f"[lun:warn] Ignoring invalid Discord emoji: {s!r}")
    return None


def _gen_id(prefix: str = "lun") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _emoji_to_api_str(value: Any) -> str | None:
    parsed = _parse_emoji(value)
    if parsed is None:
        return None
    if "id" in parsed:
        prefix = "a" if parsed.get("animated") else ""
        return f"<{prefix}:{parsed['name']}:{parsed['id']}>"
    return parsed["name"]


# ---------- Formatters & Markdown Helpers (fmt namespace) ----------
def _fmt_timestamp(value: int | float | str | datetime | None = None, style: str = "f") -> str:
    if value is None:
        ts = int(time.time())
    elif isinstance(value, (int, float)):
        ts = int(value)
    else:
        ts = int(_parse_iso_datetime(value).timestamp())
    valid_styles = {"t", "T", "d", "D", "f", "F", "R"}
    st = style if style in valid_styles else "f"
    return f"<t:{ts}:{st}>"


def _fmt_progress_bar(current: float, total: float, width: int = 12, fill: str = "█", empty: str = "░") -> str:
    w = max(4, min(40, int(width)))
    ratio = 0.0 if total <= 0 else max(0.0, min(1.0, float(current) / float(total)))
    filled = round(ratio * w)
    return (fill * filled) + (empty * (w - filled))


def _fmt_currency(amount: float | int, symbol: str = "", decimals: int = 0) -> str:
    d = max(0, min(6, int(decimals)))
    formatted = f"{float(amount):,.{d}f}"
    return f"{symbol}{formatted}" if symbol else formatted


def _fmt_escape(text: Any) -> str:
    s = _MARKDOWN_ESCAPE_RE.sub(r"\\\1", str(text))
    return s.replace("@everyone", "@\u200beveryone").replace("@here", "@\u200bhere")


def _fmt_truncate(text: Any, limit: int = 2000, suffix: str = "...") -> str:
    s = str(text)
    lim = max(1, int(limit))
    if len(s) <= lim:
        return s
    cut = max(0, lim - len(suffix))
    return s[:cut] + suffix


def _fmt_chunk(text: Any, limit: int = 2000) -> list[str]:
    s = str(text)
    lim = max(1, int(limit))
    if len(s) <= lim:
        return [s] if s else [""]
    chunks: list[str] = []
    remaining = s
    while remaining:
        if len(remaining) <= lim:
            chunks.append(remaining)
            break
        split_at = remaining.rfind("\n", 0, lim + 1)
        if split_at <= 0:
            split_at = remaining.rfind(" ", 0, lim + 1)
        if split_at <= 0:
            split_at = lim
        chunks.append(remaining[:split_at].rstrip("\n"))
        remaining = remaining[split_at:].lstrip("\n")
    return chunks or [""]


fmt_namespace: dict[str, Any] = {
    "timestamp": _fmt_timestamp,
    "user": lambda uid: f"<@{uid}>",
    "role": lambda rid: f"<@&{rid}>",
    "channel": lambda cid: f"<#{cid}>",
    "slash": lambda name, cid: f"</{name}:{cid}>",
    "guild_nav": lambda kind="browse": f"<id:{kind}>",
    "bold": lambda t: f"**{t}**",
    "italic": lambda t: f"*{t}*",
    "underline": lambda t: f"__{t}__",
    "strike": lambda t: f"~~{t}~~",
    "spoiler": lambda t: f"||{t}||",
    "inline": lambda t: f"`{str(t).replace('`', '')}`",
    "code": lambda t, lang="": f"```{lang}\n{t}\n```",
    "quote": lambda t: "\n".join(f"> {line}" for line in str(t).splitlines()),
    "subtext": lambda t: "\n".join(f"-# {line}" for line in str(t).splitlines()),
    "heading": lambda t, level=1: f"{'#' * max(1, min(3, int(level)))} {t}",
    "masked_link": lambda label, url: f"[{label}]({url})",
    "progress_bar": _fmt_progress_bar,
    "currency": _fmt_currency,
    "escape": _fmt_escape,
    "truncate": _fmt_truncate,
    "chunk": _fmt_chunk,
}


# ---------- Component & Modal Data Structures ----------
@dataclass
class V2Component:
    payload: dict[str, Any]
    button_callbacks: dict[str, Any] = field(default_factory=dict)
    select_callbacks: dict[str, Any] = field(default_factory=dict)
    files: list[Any] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return dict(self.payload)

    def to_json(self) -> str:
        return json.dumps(self.payload, ensure_ascii=False, indent=2)

    def with_accent(self, color: Any) -> V2Component:
        new_payload = dict(self.payload)
        parsed = _parse_color(color)
        if parsed is None:
            new_payload.pop("accent_color", None)
        else:
            new_payload["accent_color"] = parsed
        return V2Component(
            payload=new_payload,
            button_callbacks=dict(self.button_callbacks),
            select_callbacks=dict(self.select_callbacks),
            files=list(self.files),
        )

    def as_spoiler(self, spoiler: bool = True) -> V2Component:
        new_payload = dict(self.payload)
        new_payload["spoiler"] = bool(spoiler)
        return V2Component(
            payload=new_payload,
            button_callbacks=dict(self.button_callbacks),
            select_callbacks=dict(self.select_callbacks),
            files=list(self.files),
        )


@dataclass
class ModalDef:
    payload: dict[str, Any]
    custom_id: str
    on_submit: Any | None = None


def _collect_children(
    children: list[Any],
    *,
    allow_text_coerce: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any], list[Any]]:
    payloads: list[dict[str, Any]] = []
    btn_cbs: dict[str, Any] = {}
    sel_cbs: dict[str, Any] = {}
    files: list[Any] = []

    for child in children:
        if isinstance(child, V2Component):
            payloads.append(child.payload)
            btn_cbs.update(child.button_callbacks)
            sel_cbs.update(child.select_callbacks)
            files.extend(child.files)
        elif allow_text_coerce and isinstance(child, str):
            payloads.append({"type": 10, "content": child})
        elif isinstance(child, dict):
            payloads.append(child)
        else:
            raise TypeError(f"Unsupported component child: {child!r}")
    return payloads, btn_cbs, sel_cbs, files


def _validate_button(node: dict[str, Any]) -> None:
    style = node.get("style")
    if style == 6:  # Premium SKU button — no label, emoji, url, or custom_id allowed
        if not node.get("sku_id"):
            raise ValueError("Premium button (style 6) requires a valid sku_id.")
        return
    label = str(node.get("label", ""))
    if len(label) > MAX_BUTTON_LABEL_LEN:
        raise ValueError(f"Button label exceeds {MAX_BUTTON_LABEL_LEN} characters: {label!r}")
    if not label and not node.get("emoji"):
        raise ValueError("Button must have either a label or a valid emoji.")
    if style == 5 and not str(node.get("url", "")).startswith(("http://", "https://", "discord://")):
        raise ValueError(f"Link button URL must start with http://, https://, or discord://: {node.get('url')!r}")


def validate_classic_components(root_components: list[dict[str, Any]]) -> None:
    """Validate classic (non-V2) message components (ActionRows containing buttons or selects)."""
    if len(root_components) > MAX_CLASSIC_ACTION_ROWS:
        raise ValueError(f"Classic messages support at most {MAX_CLASSIC_ACTION_ROWS} ActionRows (got {len(root_components)}).")
    seen_ids: set[str] = set()
    for row in root_components:
        if row.get("type") != 1:
            raise ValueError("Classic message top-level components must be ActionRow (type 1). Use send_v2() for Components V2.")
        children = row.get("components", [])
        if not children:
            raise ValueError("ActionRow must contain at least one component.")
        types = [c.get("type") for c in children]
        if any(t == 2 for t in types):
            if any(t != 2 for t in types):
                raise ValueError("ActionRow cannot mix buttons with select menus.")
            if len(children) > MAX_ACTION_ROW_BUTTONS:
                raise ValueError(f"ActionRow supports at most {MAX_ACTION_ROW_BUTTONS} buttons.")
        elif len(children) > 1:
            raise ValueError("ActionRow supports only 1 select menu per row.")
        for child in children:
            ctype = child.get("type")
            if ctype not in (2, 3, 5, 6, 7, 8):
                raise ValueError(f"Component type {ctype} is not valid in classic ActionRow messages.")
            cid = child.get("custom_id")
            if cid is not None:
                cid_str = str(cid)
                if len(cid_str) > MAX_CUSTOM_ID_LEN:
                    raise ValueError(f"custom_id exceeds {MAX_CUSTOM_ID_LEN} chars: {cid_str!r}")
                if cid_str in seen_ids:
                    raise ValueError(f"Duplicate custom_id detected: {cid_str!r}")
                seen_ids.add(cid_str)
            if ctype == 2:
                _validate_button(child)
            elif ctype == 3:
                opts = child.get("options", [])
                if not (1 <= len(opts) <= MAX_SELECT_OPTIONS):
                    raise ValueError(f"StringSelect must have 1 to {MAX_SELECT_OPTIONS} options (got {len(opts)}).")


def validate_v2_payload(root_components: list[dict[str, Any]]) -> None:
    """Validate Discord Components V2 constraints before sending to the API."""
    total_nodes = 0
    total_text_chars = 0
    seen_ids: set[str] = set()

    def _visit(node: dict[str, Any], *, in_container: bool = False) -> None:
        nonlocal total_nodes, total_text_chars
        total_nodes += 1
        ctype = node.get("type")

        cid = node.get("custom_id")
        if cid is not None:
            cid_str = str(cid)
            if len(cid_str) > MAX_CUSTOM_ID_LEN:
                raise ValueError(f"custom_id exceeds {MAX_CUSTOM_ID_LEN} chars: {cid_str!r}")
            if cid_str in seen_ids:
                raise ValueError(f"Duplicate custom_id detected in Components V2 message: {cid_str!r}")
            seen_ids.add(cid_str)

        if ctype == 17:  # Container
            if in_container:
                raise ValueError("Containers (type 17) cannot be nested inside another Container.")
            for child in node.get("components", []):
                if isinstance(child, dict):
                    _visit(child, in_container=True)
            return

        if ctype == 10:  # TextDisplay
            total_text_chars += len(str(node.get("content", "")))
        elif ctype == 1:  # ActionRow
            children = node.get("components", [])
            if not children:
                raise ValueError("ActionRow must contain at least one component.")
            types = [c.get("type") for c in children]
            if any(t == 2 for t in types):
                if any(t != 2 for t in types):
                    raise ValueError("ActionRow cannot mix buttons with select menus.")
                if len(children) > MAX_ACTION_ROW_BUTTONS:
                    raise ValueError(f"ActionRow supports at most {MAX_ACTION_ROW_BUTTONS} buttons.")
            elif len(children) > 1:
                raise ValueError("ActionRow supports only 1 select menu per row.")
        elif ctype == 2:  # Button
            _validate_button(node)
        elif ctype == 3:  # StringSelect
            opts = node.get("options", [])
            if not (1 <= len(opts) <= MAX_SELECT_OPTIONS):
                raise ValueError(f"StringSelect must have between 1 and {MAX_SELECT_OPTIONS} options (got {len(opts)}).")
        elif ctype == 9:  # Section
            texts = node.get("components", [])
            if not (1 <= len(texts) <= 3):
                raise ValueError(f"Section must contain 1 to 3 TextDisplay items (got {len(texts)}).")
            accessory = node.get("accessory")
            if accessory is not None:
                if accessory.get("type") not in (2, 11):
                    raise ValueError("Section accessory must be a Button (type 2) or Thumbnail (type 11).")
                _visit(accessory, in_container=in_container)
        elif ctype == 12:  # MediaGallery
            items = node.get("items", [])
            if not (1 <= len(items) <= MAX_GALLERY_ITEMS):
                raise ValueError(f"MediaGallery must have between 1 and {MAX_GALLERY_ITEMS} items (got {len(items)}).")

        for child in node.get("components", []):
            if isinstance(child, dict):
                _visit(child, in_container=in_container)

    for comp in root_components:
        _visit(comp)

    if total_nodes > MAX_V2_COMPONENTS:
        raise ValueError(f"Components V2 message has {total_nodes} components (Discord limit is {MAX_V2_COMPONENTS}).")
    if total_text_chars > MAX_TEXT_DISPLAY_CHARS:
        raise ValueError(f"Total TextDisplay length is {total_text_chars} chars (Discord limit is {MAX_TEXT_DISPLAY_CHARS}).")


def validate_modal_payload(components: list[dict[str, Any]]) -> None:
    """Validate legacy ActionRow modals and newer Label-wrapped modal components."""
    if not (1 <= len(components) <= MAX_MODAL_COMPONENTS):
        raise ValueError(f"Discord modals support 1 to {MAX_MODAL_COMPONENTS} top-level components (got {len(components)}).")
    seen_ids: set[str] = set()
    for node in components:
        ctype = node.get("type")
        if ctype == 18:  # Label wrapper
            if not str(node.get("label", "")).strip():
                raise ValueError("Modal Label (type 18) requires a non-empty label.")
            inner = node.get("component")
            if not isinstance(inner, dict):
                raise ValueError("Modal Label (type 18) requires a nested 'component' dict.")
            cid = inner.get("custom_id")
            if cid is not None:
                cid_str = str(cid)
                if cid_str in seen_ids:
                    raise ValueError(f"Duplicate custom_id in modal: {cid_str!r}")
                seen_ids.add(cid_str)
        elif ctype == 1:  # Legacy ActionRow
            for inner in node.get("components", []):
                cid = inner.get("custom_id")
                if cid is not None:
                    cid_str = str(cid)
                    if cid_str in seen_ids:
                        raise ValueError(f"Duplicate custom_id in modal: {cid_str!r}")
                    seen_ids.add(cid_str)
        elif ctype == 10:  # TextDisplay in modal
            continue
        else:
            raise ValueError(f"Unsupported top-level modal component type: {ctype!r}")


# ---------- Components V2 & Classic Builders ----------
def ui_text(content: Any) -> V2Component:
    return V2Component(payload={"type": 10, "content": str(content)})


def ui_separator(divider: bool = True, spacing: str | int = "small") -> V2Component:
    sp = SEPARATOR_SPACING.get(str(spacing).lower(), 1) if isinstance(spacing, str) else int(spacing)
    if sp not in (1, 2):
        sp = 1
    return V2Component(payload={"type": 14, "divider": bool(divider), "spacing": sp})


def ui_thumbnail(url: str, description: str | None = None, spoiler: bool = False) -> V2Component:
    payload: dict[str, Any] = {
        "type": 11,
        "media": {"url": str(url)},
        "spoiler": bool(spoiler),
    }
    if description:
        payload["description"] = str(description)
    return V2Component(payload=payload)


def ui_gallery(items: list[Any]) -> V2Component:
    gallery_items: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, str):
            gallery_items.append({"media": {"url": item}})
        elif isinstance(item, dict):
            entry: dict[str, Any] = {
                "media": {"url": str(item["url"])},
                "spoiler": bool(item.get("spoiler", False)),
            }
            if item.get("description"):
                entry["description"] = str(item["description"])
            gallery_items.append(entry)
    return V2Component(payload={"type": 12, "items": gallery_items})


def ui_file(path_or_name: str, spoiler: bool = False) -> V2Component:
    filename = Path(path_or_name).name
    file_entry: Any = {"path": str(path_or_name), "spoiler": bool(spoiler)} if spoiler else str(path_or_name)
    return V2Component(
        payload={
            "type": 13,
            "file": {"url": f"attachment://{filename}"},
            "spoiler": bool(spoiler),
        },
        files=[file_entry],
    )


def ui_section(texts: list[Any], accessory: V2Component | None = None) -> V2Component:
    text_payloads, btn_cbs, sel_cbs, files = _collect_children(texts, allow_text_coerce=True)
    payload: dict[str, Any] = {"type": 9, "components": text_payloads}
    if accessory is not None:
        if accessory.payload.get("type") not in (2, 11):
            raise ValueError("ui.section accessory must be a ui.button(...) or ui.thumbnail(...).")
        payload["accessory"] = accessory.payload
        btn_cbs.update(accessory.button_callbacks)
        sel_cbs.update(accessory.select_callbacks)
        files.extend(accessory.files)
    return V2Component(payload=payload, button_callbacks=btn_cbs, select_callbacks=sel_cbs, files=files)


def ui_row(items: list[Any]) -> V2Component:
    payloads, btn_cbs, sel_cbs, files = _collect_children(items)
    return V2Component(
        payload={"type": 1, "components": payloads},
        button_callbacks=btn_cbs,
        select_callbacks=sel_cbs,
        files=files,
    )


def ui_container(children: list[Any], opts: dict[str, Any] | None = None) -> V2Component:
    opts = opts or {}
    payloads, btn_cbs, sel_cbs, files = _collect_children(children, allow_text_coerce=True)
    payload: dict[str, Any] = {
        "type": 17,
        "components": payloads,
        "spoiler": bool(opts.get("spoiler", False)),
    }
    accent = _parse_color(opts.get("accent", opts.get("color")))
    if accent is not None:
        payload["accent_color"] = accent
    return V2Component(payload=payload, button_callbacks=btn_cbs, select_callbacks=sel_cbs, files=files)


def ui_button(label: str = "", opts: dict[str, Any] | None = None) -> V2Component:
    opts = opts or {}
    style_key = str(opts.get("style", "primary")).lower()
    style = BUTTON_STYLES.get(style_key, 1)
    if style == 6:
        return ui_premium_button(opts["sku_id"], opts)

    payload: dict[str, Any] = {
        "type": 2,
        "style": style,
        "disabled": bool(opts.get("disabled", False)),
    }
    if label != "":
        payload["label"] = str(label)[:MAX_BUTTON_LABEL_LEN]
    emoji = _parse_emoji(opts.get("emoji"))
    if emoji:
        payload["emoji"] = emoji
    if not payload.get("label") and not payload.get("emoji"):
        payload["label"] = "Button"

    btn_cbs: dict[str, Any] = {}
    if style == 5:
        payload["url"] = str(opts.get("url", "https://discord.com"))
    else:
        cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("btn"))[:MAX_CUSTOM_ID_LEN]
        payload["custom_id"] = cid
        cb = opts.get("on_click")
        if cb is not None:
            btn_cbs[cid] = cb
    return V2Component(payload=payload, button_callbacks=btn_cbs)


def ui_link_button(label: str, url: str, opts: dict[str, Any] | None = None) -> V2Component:
    merged = dict(opts or {})
    merged["style"] = "link"
    merged["url"] = url
    return ui_button(label, merged)


def ui_premium_button(sku_id: str | int, opts: dict[str, Any] | None = None) -> V2Component:
    opts = opts or {}
    return V2Component(payload={
        "type": 2,
        "style": 6,
        "sku_id": str(sku_id),
        "disabled": bool(opts.get("disabled", False)),
    })


def ui_select(placeholder: str, options: list[dict[str, Any]], opts: dict[str, Any] | None = None) -> V2Component:
    opts = opts or {}
    cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("sel"))[:MAX_CUSTOM_ID_LEN]
    built_opts: list[dict[str, Any]] = []
    for opt in options:
        if isinstance(opt, str):
            opt = {"label": opt, "value": opt}
        entry: dict[str, Any] = {
            "label": str(opt["label"])[:100],
            "value": str(opt.get("value", opt["label"]))[:100],
            "default": bool(opt.get("default", False)),
        }
        if opt.get("description"):
            entry["description"] = str(opt["description"])[:100]
        emoji = _parse_emoji(opt.get("emoji"))
        if emoji:
            entry["emoji"] = emoji
        built_opts.append(entry)

    payload: dict[str, Any] = {
        "type": 3,
        "custom_id": cid,
        "placeholder": str(placeholder)[:150],
        "options": built_opts,
        "min_values": int(opts.get("min", 1)),
        "max_values": int(opts.get("max", 1)),
        "disabled": bool(opts.get("disabled", False)),
    }
    sel_cbs: dict[str, Any] = {}
    if opts.get("on_select") is not None:
        sel_cbs[cid] = opts["on_select"]
    return V2Component(payload=payload, select_callbacks=sel_cbs)


def _entity_select(comp_type: int, placeholder: str, opts: dict[str, Any] | None = None) -> V2Component:
    opts = opts or {}
    cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("esel"))[:MAX_CUSTOM_ID_LEN]
    payload: dict[str, Any] = {
        "type": comp_type,
        "custom_id": cid,
        "placeholder": str(placeholder)[:150],
        "min_values": int(opts.get("min", 1)),
        "max_values": int(opts.get("max", 1)),
        "disabled": bool(opts.get("disabled", False)),
    }
    if comp_type == 8 and opts.get("channel_types"):
        resolved_types: list[int] = []
        for ct in opts["channel_types"]:
            if isinstance(ct, int):
                resolved_types.append(ct)
            elif str(ct).lower() in CHANNEL_TYPES:
                resolved_types.append(CHANNEL_TYPES[str(ct).lower()])
        if resolved_types:
            payload["channel_types"] = resolved_types

    if opts.get("default_values"):
        dv_type_map = {5: "user", 6: "role", 8: "channel"}
        dv_list = []
        for dv in opts["default_values"]:
            if isinstance(dv, dict):
                dv_list.append({"id": str(dv["id"]), "type": str(dv.get("type", dv_type_map.get(comp_type, "user")))})
            elif comp_type in dv_type_map:
                dv_list.append({"id": str(dv), "type": dv_type_map[comp_type]})
        if dv_list:
            payload["default_values"] = dv_list

    sel_cbs: dict[str, Any] = {}
    if opts.get("on_select") is not None:
        sel_cbs[cid] = opts["on_select"]
    return V2Component(payload=payload, select_callbacks=sel_cbs)


# ---------- Modal & Modal V2 Builders (all previously missing functions fixed!) ----------
def ui_input(label: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
    opts = opts or {}
    style_val = 2 if str(opts.get("style", "short")).lower() in ("paragraph", "long", "multi") else 1
    cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("inp"))[:MAX_CUSTOM_ID_LEN]
    text_input: dict[str, Any] = {
        "type": 4,
        "custom_id": cid,
        "label": str(label)[:45],
        "style": style_val,
        "required": bool(opts.get("required", True)),
    }
    if opts.get("placeholder") is not None:
        text_input["placeholder"] = str(opts["placeholder"])[:100]
    if opts.get("value") is not None:
        text_input["value"] = str(opts["value"])
    if opts.get("min") is not None:
        text_input["min_length"] = int(opts["min"])
    if opts.get("max") is not None:
        text_input["max_length"] = int(opts["max"])
    if opts.get("bare"):
        # Bare TextInput (type 4) for nesting directly inside ui.label(...)
        text_input.pop("label", None)
        return text_input
    return {"type": 1, "components": [text_input]}


def _build_choice_group_options(options: list[Any]) -> list[dict[str, Any]]:
    built: list[dict[str, Any]] = []
    for opt in options:
        if isinstance(opt, dict):
            entry: dict[str, Any] = {
                "label": str(opt["label"])[:100],
                "value": str(opt.get("value", opt["label"]))[:100],
            }
            if opt.get("description"):
                entry["description"] = str(opt["description"])[:100]
            if opt.get("default") is not None:
                entry["default"] = bool(opt["default"])
            built.append(entry)
        else:
            s = str(opt)[:100]
            built.append({"label": s, "value": s})
    return built


def ui_label(label: str, component: V2Component | dict[str, Any], opts: dict[str, Any] | None = None) -> dict[str, Any]:
    """Modal V2 Label wrapper (type 18). Auto-unwraps single-item ActionRow from ui.input()."""
    opts = opts or {}
    inner = component.payload if isinstance(component, V2Component) else dict(component)
    if inner.get("type") == 1 and len(inner.get("components", [])) == 1:
        inner = dict(inner["components"][0])
        if inner.get("type") == 4:
            # Label supplies the field title instead of TextInput.label
            inner.pop("label", None)
    payload: dict[str, Any] = {
        "type": 18,
        "label": str(label)[:45],
        "component": inner,
    }
    if opts.get("description"):
        payload["description"] = str(opts["description"])[:100]
    return payload


def ui_file_upload(opts: dict[str, Any] | None = None) -> dict[str, Any]:
    """Modal V2 FileUpload control (type 19) — place inside ui.label(...)."""
    opts = opts or {}
    cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("fup"))[:MAX_CUSTOM_ID_LEN]
    return {
        "type": 19,
        "custom_id": cid,
        "min_values": max(0, min(10, int(opts.get("min", 0)))),
        "max_values": max(1, min(10, int(opts.get("max", 1)))),
        "required": bool(opts.get("required", True)),
    }


def ui_radio_group(options: list[Any], opts: dict[str, Any] | None = None) -> dict[str, Any]:
    """Modal V2 RadioGroup control (type 21) — place inside ui.label(...)."""
    opts = opts or {}
    cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("radio"))[:MAX_CUSTOM_ID_LEN]
    built = _build_choice_group_options(options)
    if not (2 <= len(built) <= 10):
        raise ValueError(f"RadioGroup must have 2 to 10 options (got {len(built)}).")
    return {
        "type": 21,
        "custom_id": cid,
        "options": built,
        "required": bool(opts.get("required", True)),
    }


def ui_checkbox_group(options: list[Any], opts: dict[str, Any] | None = None) -> dict[str, Any]:
    """Modal V2 CheckboxGroup control (type 22) — place inside ui.label(...)."""
    opts = opts or {}
    cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("cbg"))[:MAX_CUSTOM_ID_LEN]
    built = _build_choice_group_options(options)
    if not (1 <= len(built) <= 10):
        raise ValueError(f"CheckboxGroup must have 1 to 10 options (got {len(built)}).")
    payload: dict[str, Any] = {
        "type": 22,
        "custom_id": cid,
        "options": built,
        "required": bool(opts.get("required", False)),
    }
    if opts.get("min") is not None:
        payload["min_values"] = max(0, min(len(built), int(opts["min"])))
    if opts.get("max") is not None:
        payload["max_values"] = max(1, min(len(built), int(opts["max"])))
    return payload


def ui_checkbox(opts: dict[str, Any] | None = None) -> dict[str, Any]:
    """Modal V2 single Checkbox control (type 23) — place inside ui.label(...)."""
    opts = opts or {}
    cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("chk"))[:MAX_CUSTOM_ID_LEN]
    return {
        "type": 23,
        "custom_id": cid,
        "default": bool(opts.get("default", False)),
    }


def ui_modal(title: str, inputs: list[Any], opts: dict[str, Any] | None = None) -> ModalDef:
    opts = opts or {}
    normalized: list[dict[str, Any]] = []
    for item in inputs:
        if isinstance(item, V2Component):
            normalized.append(item.payload)
        elif isinstance(item, str):
            normalized.append({"type": 10, "content": item})
        elif isinstance(item, dict):
            normalized.append(item)
        else:
            raise TypeError(f"Unsupported modal item: {item!r}")

    validate_modal_payload(normalized)
    cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("modal"))[:MAX_CUSTOM_ID_LEN]
    payload = {
        "custom_id": cid,
        "title": str(title)[:45],
        "components": normalized,
    }
    return ModalDef(payload=payload, custom_id=cid, on_submit=opts.get("on_submit"))


def build_discord_module(interp: Interpreter) -> dict[str, Any]:
    import discord
    from discord import app_commands
    from discord.ext import commands
    from discord.http import Route

    TYPE_MAP = {
        "str": str,
        "string": str,
        "int": int,
        "float": float,
        "bool": bool,
        "user": discord.User,
        "member": discord.Member,
        "channel": discord.abc.GuildChannel,
        "role": discord.Role,
        "attachment": discord.Attachment,
    }

    def ui_embed(opts: dict[str, Any] | discord.Embed) -> discord.Embed:
        if isinstance(opts, discord.Embed):
            return opts
        parsed_color = _parse_color(opts.get("color"))
        embed_color = parsed_color if parsed_color is not None else discord.Color.blurple()
        embed = discord.Embed(
            title=opts.get("title"),
            description=opts.get("description"),
            color=embed_color,
            url=opts.get("url"),
        )
        if opts.get("thumbnail"):
            embed.set_thumbnail(url=str(opts["thumbnail"]))
        if opts.get("image"):
            embed.set_image(url=str(opts["image"]))
        if opts.get("footer"):
            footer_opts = opts["footer"]
            if isinstance(footer_opts, dict):
                embed.set_footer(text=str(footer_opts.get("text", "")), icon_url=footer_opts.get("icon_url"))
            else:
                embed.set_footer(text=str(footer_opts))
        if opts.get("author"):
            author_opts = opts["author"]
            if isinstance(author_opts, dict):
                embed.set_author(
                    name=str(author_opts.get("name", "")),
                    url=author_opts.get("url"),
                    icon_url=author_opts.get("icon_url"),
                )
            else:
                embed.set_author(name=str(author_opts))
        if opts.get("timestamp") is not None:
            ts = opts["timestamp"]
            if ts in (True, "now"):
                embed.timestamp = discord.utils.utcnow()
            elif ts is not False:
                embed.timestamp = _parse_iso_datetime(ts)
        for f in opts.get("fields", []):
            embed.add_field(
                name=str(f["name"]),
                value=str(f["value"]),
                inline=bool(f.get("inline", True)),
            )
        return embed

    def ui_embed_preset(kind: str, title: str, description: str = "", opts: dict[str, Any] | None = None) -> discord.Embed:
        merged = dict(opts or {})
        merged.setdefault("title", title)
        if description:
            merged.setdefault("description", description)
        merged["color"] = EMBED_PRESETS.get(str(kind).lower(), EMBED_PRESETS["info"])
        return ui_embed(merged)

    def _coerce_embed(val: Any) -> discord.Embed:
        return val if isinstance(val, discord.Embed) else ui_embed(val)

    def _resolve_local_file(raw_path: str) -> Path:
        p = Path(raw_path)
        if p.is_absolute():
            return p
        base = getattr(interp, "base_dir", Path.cwd())
        return base / p

    def _build_classic_kwargs(text: Any, opts: dict[str, Any], *, is_edit: bool = False) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        # Smart overload: allow passing an Embed directly as the first argument
        if isinstance(text, discord.Embed):
            kwargs["embed"] = text
        elif text is not None:
            kwargs["content"] = str(text)

        if opts.get("clear_embeds"):
            kwargs["embeds"] = []
        elif opts.get("embed") is not None:
            kwargs["embed"] = _coerce_embed(opts["embed"])
        if opts.get("embeds") is not None:
            kwargs["embeds"] = [_coerce_embed(e) for e in opts["embeds"]]

        if opts.get("file") is not None:
            fp = _resolve_local_file(str(opts["file"]))
            kwargs["file"] = discord.File(str(fp), spoiler=bool(opts.get("spoiler", False)))
        if opts.get("files") is not None:
            built_files = []
            for f in opts["files"]:
                if isinstance(f, dict):
                    fp = _resolve_local_file(str(f["path"]))
                    built_files.append(discord.File(str(fp), spoiler=bool(f.get("spoiler", False))))
                else:
                    fp = _resolve_local_file(str(f))
                    built_files.append(discord.File(str(fp)))
            kwargs["attachments" if is_edit else "files"] = built_files

        if opts.get("allowed_mentions") is not None:
            am = opts["allowed_mentions"]
            kwargs["allowed_mentions"] = discord.AllowedMentions(
                everyone=bool(am.get("everyone", False)),
                users=bool(am.get("users", True)),
                roles=bool(am.get("roles", False)),
                replied_user=bool(am.get("replied_user", True)),
            )

        if not is_edit:
            if opts.get("tts"):
                kwargs["tts"] = True
            if opts.get("silent"):
                kwargs["silent"] = True
            if opts.get("delete_after") is not None:
                kwargs["delete_after"] = float(opts["delete_after"])
            if opts.get("poll") is not None:
                kwargs["poll"] = opts["poll"]
            if opts.get("stickers") is not None:
                kwargs["stickers"] = opts["stickers"]

        if opts.get("suppress_embeds") is not None:
            kwargs["suppress" if is_edit else "suppress_embeds"] = bool(opts["suppress_embeds"])

        return kwargs

    def ui_poll(question: str, answers: list[Any], opts: dict[str, Any] | None = None) -> discord.Poll:
        opts = opts or {}
        duration_hours = float(opts.get("duration_hours", opts.get("duration", 24)))
        poll = discord.Poll(
            question=str(question)[:300],
            duration=timedelta(hours=duration_hours),
            multiple=bool(opts.get("multiselect", opts.get("multiple", False))),
        )
        for a in answers:
            if isinstance(a, dict):
                emoji = _parse_emoji(a.get("emoji"), warn=False)
                emoji_arg = emoji.get("name") if emoji and "id" not in emoji else _emoji_to_api_str(a.get("emoji"))
                poll.add_answer(text=str(a["text"])[:55], emoji=emoji_arg)
            else:
                poll.add_answer(text=str(a)[:55])
        return poll

    def _match_handler(
        persistent: dict[str, Any],
        inline: OrderedDict[str, Any],
        custom_id: str,
    ) -> Any | None:
        if custom_id in persistent:
            return persistent[custom_id]
        best_pattern = ""
        best_fn: Any | None = None
        for pattern, fn in persistent.items():
            if pattern.endswith("*"):
                prefix = pattern[:-1]
                if custom_id.startswith(prefix) and len(prefix) > len(best_pattern):
                    best_pattern = prefix
                    best_fn = fn
        if best_fn is not None:
            return best_fn
        return inline.get(custom_id)

    def _extract_modal_fields(components: list[dict[str, Any]], resolved: dict[str, Any] | None = None) -> dict[str, Any]:
        resolved = resolved or {}
        fields: dict[str, Any] = {}

        def _value_for(comp: dict[str, Any]) -> Any:
            ctype = comp.get("type")
            if ctype == 4:  # TextInput
                return comp.get("value", "")
            if ctype == 23:  # Checkbox
                return bool(comp.get("value", False))
            if ctype == 21:  # RadioGroup (single selection: value or fallback values)
                return comp.get("value", comp.get("values"))
            if ctype == 22:  # CheckboxGroup (multi selection)
                return comp.get("values", [])
            if ctype == 19:  # FileUpload
                ids = comp.get("values", [])
                attachments = resolved.get("attachments", {})
                return [attachments[i] for i in ids if i in attachments] or ids
            if ctype in (3, 5, 6, 7, 8):  # Selects
                return comp.get("values", [])
            return comp.get("value", comp.get("values", ""))

        def _visit(node: dict[str, Any]) -> None:
            if node.get("type") == 18:  # Label wrapper
                inner = node.get("component")
                if isinstance(inner, dict) and "custom_id" in inner:
                    fields[inner["custom_id"]] = _value_for(inner)
                return
            if "custom_id" in node and node.get("type") != 1:
                fields[node["custom_id"]] = _value_for(node)
            for child in node.get("components", []):
                if isinstance(child, dict):
                    _visit(child)

        for row in components:
            _visit(row)
        return fields

    def _parse_permissions_overwrite(perms: dict[str, Any]) -> discord.PermissionOverwrite:
        valid: dict[str, bool | None] = {}
        for k, v in perms.items():
            valid[str(k)] = None if v is None else bool(v)
        return discord.PermissionOverwrite(**valid)

    class UserWrapper:
        def __init__(self, user: discord.User | discord.Member, bot_wrap: BotWrapper | None = None) -> None:
            self._raw = user
            self._bot = bot_wrap
            self.id: str = str(user.id)
            self.name: str = user.display_name
            self.username: str = user.name
            self.nickname: str | None = getattr(user, "nick", None)
            self.mention: str = user.mention
            self.is_bot: bool = user.bot
            self.avatar_url: str = str(user.display_avatar.url)
            self.banner_url: str | None = str(user.banner.url) if getattr(user, "banner", None) else None
            self.accent_color: str | None = (
                f"#{user.accent_color.value:06x}" if getattr(user, "accent_color", None) else None
            )
            self.created_at: str = user.created_at.isoformat() if user.created_at else ""
            self.joined_at: str | None = (
                user.joined_at.isoformat() if isinstance(user, discord.Member) and user.joined_at else None
            )
            self.premium_since: str | None = (
                user.premium_since.isoformat()
                if isinstance(user, discord.Member) and user.premium_since
                else None
            )
            self.timed_out_until: str | None = (
                user.timed_out_until.isoformat()
                if isinstance(user, discord.Member) and user.timed_out_until
                else None
            )
            self.voice_channel_id: str | None = (
                str(user.voice.channel.id)
                if isinstance(user, discord.Member) and user.voice and user.voice.channel
                else None
            )
            self.is_admin: bool = (
                bool(user.guild_permissions.administrator) if isinstance(user, discord.Member) else False
            )
            self.roles: list[dict[str, str]] = (
                [{"id": str(r.id), "name": r.name} for r in user.roles if not r.is_default()]
                if isinstance(user, discord.Member)
                else []
            )

        def has_role(self, role_id_or_name: str | int) -> bool:
            if not isinstance(self._raw, discord.Member):
                return False
            needle = str(role_id_or_name).lower()
            return any(str(r.id) == needle or r.name.lower() == needle for r in self._raw.roles)

        def has_permission(self, permission_name: str) -> bool:
            if not isinstance(self._raw, discord.Member):
                return False
            return bool(getattr(self._raw.guild_permissions, permission_name, False))

        async def add_role(self, role_id: str | int, reason: str | None = None) -> bool:
            if not isinstance(self._raw, discord.Member):
                return False
            role = self._raw.guild.get_role(int(role_id))
            if not role:
                return False
            await self._raw.add_roles(role, reason=reason)
            return True

        async def remove_role(self, role_id: str | int, reason: str | None = None) -> bool:
            if not isinstance(self._raw, discord.Member):
                return False
            role = self._raw.guild.get_role(int(role_id))
            if not role:
                return False
            await self._raw.remove_roles(role, reason=reason)
            return True

        async def set_nick(self, nick: str | None, reason: str | None = None) -> bool:
            if not isinstance(self._raw, discord.Member):
                return False
            await self._raw.edit(nick=None if nick is None else str(nick)[:32], reason=reason)
            return True

        async def timeout(self, minutes: float, reason: str | None = None) -> bool:
            if not isinstance(self._raw, discord.Member):
                return False
            until = discord.utils.utcnow() + timedelta(minutes=float(minutes))
            await self._raw.timeout(until, reason=reason)
            return True

        async def untimeout(self, reason: str | None = None) -> bool:
            if not isinstance(self._raw, discord.Member):
                return False
            await self._raw.timeout(None, reason=reason)
            return True

        async def move_to_voice(self, channel_id: str | int | None, reason: str | None = None) -> bool:
            if not isinstance(self._raw, discord.Member):
                return False
            target = self._raw.guild.get_channel(int(channel_id)) if channel_id else None
            await self._raw.move_to(target if isinstance(target, discord.VoiceChannel) else None, reason=reason)
            return True

        async def disconnect_voice(self, reason: str | None = None) -> bool:
            return await self.move_to_voice(None, reason=reason)

        async def mute(self, value: bool = True, reason: str | None = None) -> bool:
            if not isinstance(self._raw, discord.Member):
                return False
            await self._raw.edit(mute=bool(value), reason=reason)
            return True

        async def deafen(self, value: bool = True, reason: str | None = None) -> bool:
            if not isinstance(self._raw, discord.Member):
                return False
            await self._raw.edit(deafen=bool(value), reason=reason)
            return True

        async def kick(self, reason: str | None = None) -> bool:
            if not isinstance(self._raw, discord.Member):
                return False
            await self._raw.kick(reason=reason)
            return True

        async def ban(self, reason: str | None = None, delete_days: int = 0) -> bool:
            if not isinstance(self._raw, discord.Member):
                return False
            await self._raw.ban(reason=reason, delete_message_seconds=max(0, min(7, int(delete_days))) * 86400)
            return True

        async def send_dm(self, text: Any = None, opts: dict[str, Any] | None = None) -> Any:
            opts = opts or {}
            if isinstance(text, V2Component):
                return await self.send_dm_v2(text)
            if opts.get("components") is not None and self._bot is not None:
                dm = self._raw.dm_channel or await self._raw.create_dm()
                return await ChannelWrapper(dm, self._bot).send(text, opts)
            kwargs = _build_classic_kwargs(text, opts)
            sent = await self._raw.send(**kwargs)
            return MessageWrapper(sent, self._bot) if self._bot else sent

        async def send_embed(self, embed: dict[str, Any] | discord.Embed, text: str | None = None, opts: dict[str, Any] | None = None) -> Any:
            merged = dict(opts or {})
            merged["embed"] = embed
            return await self.send_dm(text, merged)

        async def send_dm_v2(self, components: V2Component | list[Any]) -> Any:
            if self._bot is None:
                raise RuntimeError("Bot reference unavailable for send_dm_v2.")
            dm = self._raw.dm_channel or await self._raw.create_dm()
            root_payloads, files = self._bot._prepare_v2(components)
            return await self._bot._send_channel_v2(dm.id, root_payloads, files)

        def __str__(self) -> str:
            return self.mention

    class GuildWrapper:
        def __init__(self, guild: discord.Guild, bot_wrap: BotWrapper) -> None:
            self._raw = guild
            self._bot = bot_wrap
            self.id: str = str(guild.id)
            self.name: str = guild.name
            self.member_count: int = guild.member_count or 0
            self.owner_id: str | None = str(guild.owner_id) if guild.owner_id else None
            self.icon_url: str | None = str(guild.icon.url) if guild.icon else None
            self.banner_url: str | None = str(guild.banner.url) if guild.banner else None
            self.boost_level: int = guild.premium_tier
            self.boost_count: int = guild.premium_subscription_count or 0

        @property
        def channels(self) -> list[ChannelWrapper]:
            return [ChannelWrapper(c, self._bot) for c in self._raw.channels]

        @property
        def threads(self) -> list[ChannelWrapper]:
            return [ChannelWrapper(t, self._bot) for t in self._raw.threads]

        @property
        def roles(self) -> list[dict[str, Any]]:
            return [
                {"id": str(r.id), "name": r.name, "color": f"#{r.color.value:06x}", "mention": r.mention, "position": r.position}
                for r in self._raw.roles
            ]

        @property
        def emojis(self) -> list[dict[str, Any]]:
            return [{"id": str(e.id), "name": e.name, "animated": e.animated, "url": str(e.url)} for e in self._raw.emojis]

        def get_channel(self, channel_id: str | int) -> ChannelWrapper | None:
            ch = self._raw.get_channel_or_thread(int(channel_id))
            return ChannelWrapper(ch, self._bot) if ch else None

        def get_member(self, user_id: str | int) -> UserWrapper | None:
            m = self._raw.get_member(int(user_id))
            return UserWrapper(m, self._bot) if m else None

        async def fetch_member(self, user_id: str | int) -> UserWrapper:
            m = await self._raw.fetch_member(int(user_id))
            return UserWrapper(m, self._bot)

        def get_role(self, role_id: str | int) -> dict[str, Any] | None:
            role = self._raw.get_role(int(role_id))
            if not role:
                return None
            return {"id": str(role.id), "name": role.name, "color": f"#{role.color.value:06x}", "mention": role.mention}

        async def create_role(self, name: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
            opts = opts or {}
            kwargs: dict[str, Any] = {"name": str(name)[:100]}
            if opts.get("color") is not None:
                c = _parse_color(opts["color"])
                if c is not None:
                    kwargs["color"] = discord.Color(c)
            if opts.get("hoist") is not None:
                kwargs["hoist"] = bool(opts["hoist"])
            if opts.get("mentionable") is not None:
                kwargs["mentionable"] = bool(opts["mentionable"])
            if opts.get("permissions") is not None and isinstance(opts["permissions"], dict):
                kwargs["permissions"] = discord.Permissions(**{k: bool(v) for k, v in opts["permissions"].items()})
            role = await self._raw.create_role(**kwargs, reason=opts.get("reason"))
            return {"id": str(role.id), "name": role.name, "color": f"#{role.color.value:06x}", "mention": role.mention}

        async def edit_role(self, role_id: str | int, opts: dict[str, Any]) -> bool:
            role = self._raw.get_role(int(role_id))
            if not role:
                return False
            kwargs: dict[str, Any] = {}
            if opts.get("name") is not None:
                kwargs["name"] = str(opts["name"])[:100]
            if opts.get("color") is not None:
                c = _parse_color(opts["color"])
                if c is not None:
                    kwargs["color"] = discord.Color(c)
            if opts.get("hoist") is not None:
                kwargs["hoist"] = bool(opts["hoist"])
            if opts.get("mentionable") is not None:
                kwargs["mentionable"] = bool(opts["mentionable"])
            await role.edit(**kwargs, reason=opts.get("reason"))
            return True

        async def delete_role(self, role_id: str | int, reason: str | None = None) -> bool:
            role = self._raw.get_role(int(role_id))
            if not role:
                return False
            await role.delete(reason=reason)
            return True

        async def create_category(self, name: str, opts: dict[str, Any] | None = None) -> ChannelWrapper:
            opts = opts or {}
            overwrites = {}
            for target_id, perms in (opts.get("overwrites") or {}).items():
                target = self._raw.get_role(int(target_id)) or self._raw.get_member(int(target_id))
                if target and isinstance(perms, dict):
                    overwrites[target] = _parse_permissions_overwrite(perms)
            cat = await self._raw.create_category(name=str(name)[:100], overwrites=overwrites or discord.utils.MISSING)
            return ChannelWrapper(cat, self._bot)

        async def create_text_channel(
            self,
            name: str,
            category_id: str | int | None = None,
            topic: str | None = None,
            opts: dict[str, Any] | None = None,
        ) -> ChannelWrapper:
            opts = opts or {}
            category = self._raw.get_channel(int(category_id)) if category_id else None
            kwargs: dict[str, Any] = {
                "name": str(name)[:100],
                "category": category if isinstance(category, discord.CategoryChannel) else None,
                "topic": str(topic) if topic else None,
            }
            if opts.get("slowmode") is not None:
                kwargs["slowmode_delay"] = int(opts["slowmode"])
            if opts.get("nsfw") is not None:
                kwargs["nsfw"] = bool(opts["nsfw"])
            ch = await self._raw.create_text_channel(**kwargs)
            return ChannelWrapper(ch, self._bot)

        async def create_voice_channel(
            self,
            name: str,
            category_id: str | int | None = None,
            opts: dict[str, Any] | None = None,
        ) -> ChannelWrapper:
            opts = opts or {}
            category = self._raw.get_channel(int(category_id)) if category_id else None
            kwargs: dict[str, Any] = {
                "name": str(name)[:100],
                "category": category if isinstance(category, discord.CategoryChannel) else None,
            }
            if opts.get("user_limit") is not None:
                kwargs["user_limit"] = int(opts["user_limit"])
            if opts.get("bitrate") is not None:
                kwargs["bitrate"] = int(opts["bitrate"])
            ch = await self._raw.create_voice_channel(**kwargs)
            return ChannelWrapper(ch, self._bot)

        async def create_forum_channel(
            self,
            name: str,
            category_id: str | int | None = None,
            topic: str | None = None,
        ) -> ChannelWrapper:
            category = self._raw.get_channel(int(category_id)) if category_id else None
            ch = await self._raw.create_forum(
                name=str(name)[:100],
                category=category if isinstance(category, discord.CategoryChannel) else None,
                topic=str(topic) if topic else discord.utils.MISSING,
            )
            return ChannelWrapper(ch, self._bot)

        async def fetch_bans(self, limit: int = 50) -> list[dict[str, Any]]:
            items: list[dict[str, Any]] = []
            async for entry in self._raw.bans(limit=max(1, min(1000, int(limit)))):
                items.append({"user_id": str(entry.user.id), "username": entry.user.name, "reason": entry.reason})
            return items

        async def ban_user(self, user_id: str | int, reason: str | None = None, delete_days: int = 0) -> None:
            await self._raw.ban(
                discord.Object(id=int(user_id)),
                reason=reason,
                delete_message_seconds=max(0, min(7, int(delete_days))) * 86400,
            )

        async def unban_user(self, user_id: str | int, reason: str | None = None) -> None:
            await self._raw.unban(discord.Object(id=int(user_id)), reason=reason)

        async def fetch_audit_logs(self, limit: int = 20, action: str | None = None) -> list[dict[str, Any]]:
            act = getattr(discord.AuditLogAction, str(action), None) if action else None
            entries: list[dict[str, Any]] = []
            async for entry in self._raw.audit_logs(limit=max(1, min(100, int(limit))), action=act):
                entries.append({
                    "id": str(entry.id),
                    "action": str(entry.action.name),
                    "user_id": str(entry.user.id) if entry.user else None,
                    "target_id": str(getattr(entry.target, "id", "")) or None,
                    "reason": entry.reason,
                    "created_at": entry.created_at.isoformat(),
                })
            return entries

        async def create_scheduled_event(self, name: str, start_time_iso: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
            opts = opts or {}
            start_time = _parse_iso_datetime(start_time_iso)
            kwargs: dict[str, Any] = {
                "name": str(name)[:100],
                "start_time": start_time,
                "description": opts.get("description"),
                "privacy_level": discord.PrivacyLevel.guild_only,
            }
            if opts.get("end_time"):
                kwargs["end_time"] = _parse_iso_datetime(opts["end_time"])
            if opts.get("image"):
                kwargs["image"] = opts["image"]

            channel_id = opts.get("channel_id")
            location = opts.get("location")
            entity_type_name = str(opts.get("type", "external" if location else "voice")).lower()
            if entity_type_name == "stage" and channel_id:
                kwargs["channel"] = self._raw.get_channel(int(channel_id))
                kwargs["entity_type"] = discord.EntityType.stage_instance
            elif entity_type_name == "voice" and channel_id:
                kwargs["channel"] = self._raw.get_channel(int(channel_id))
                kwargs["entity_type"] = discord.EntityType.voice
            else:
                kwargs["entity_type"] = discord.EntityType.external
                kwargs["location"] = str(location or "TBD")
                kwargs.setdefault("end_time", kwargs["start_time"] + timedelta(hours=1))

            event = await self._raw.create_scheduled_event(**{k: v for k, v in kwargs.items() if v is not None})
            return {"id": str(event.id), "name": event.name, "url": event.url}

        async def delete_scheduled_event(self, event_id: str | int) -> None:
            route = Route(
                "DELETE",
                "/guilds/{guild_id}/scheduled-events/{event_id}",
                guild_id=self._raw.id,
                event_id=int(event_id),
            )
            await self._bot.client.http.request(route)

        async def list_soundboard_sounds(self) -> Any:
            route = Route("GET", "/guilds/{guild_id}/soundboard-sounds", guild_id=self._raw.id)
            return await self._bot.client.http.request(route)

        async def get_automod_rules(self) -> Any:
            route = Route("GET", "/guilds/{guild_id}/auto-moderation/rules", guild_id=self._raw.id)
            return await self._bot.client.http.request(route)

        async def create_automod_rule(self, payload: dict[str, Any]) -> dict[str, Any]:
            route = Route("POST", "/guilds/{guild_id}/auto-moderation/rules", guild_id=self._raw.id)
            return await self._bot.client.http.request(route, json=payload)

        async def delete_automod_rule(self, rule_id: str | int) -> None:
            route = Route(
                "DELETE",
                "/guilds/{guild_id}/auto-moderation/rules/{rule_id}",
                guild_id=self._raw.id,
                rule_id=int(rule_id),
            )
            await self._bot.client.http.request(route)

        async def search_messages(self, opts: dict[str, Any] | None = None) -> dict[str, Any]:
            """Passthrough for Discord Guild Messages Search API (verify params against current Discord docs)."""
            opts = opts or {}
            params: dict[str, Any] = {}
            key_map = {
                "content": "content",
                "author_id": "author_id",
                "channel_id": "channel_id",
                "mentions": "mentions",
                "has": "has",
                "pinned": "pinned",
                "before": "max_id",
                "after": "min_id",
                "limit": "limit",
            }
            for lun_key, api_key in key_map.items():
                if opts.get(lun_key) is not None:
                    val = opts[lun_key]
                    params[api_key] = ",".join(str(v) for v in val) if isinstance(val, list) else str(val)
            route = Route("GET", "/guilds/{guild_id}/messages/search", guild_id=self._raw.id)
            return await self._bot.client.http.request(route, params=params)

    class ChannelWrapper:
        def __init__(self, ch: Any, bot_wrap: BotWrapper) -> None:
            self._raw = ch
            self._bot = bot_wrap
            self.id: str = str(getattr(ch, "id", ""))
            self.name: str = str(getattr(ch, "name", "dm"))
            self.type: str = str(getattr(ch, "type", "unknown"))
            self.topic: str | None = getattr(ch, "topic", None)
            self.nsfw: bool = bool(getattr(ch, "nsfw", False))
            self.slowmode_delay: int = int(getattr(ch, "slowmode_delay", 0) or 0)
            self.category_id: str | None = str(ch.category_id) if getattr(ch, "category_id", None) else None

        @property
        def available_tags(self) -> list[dict[str, Any]]:
            tags = getattr(self._raw, "available_tags", None) or []
            return [{"id": str(t.id), "name": t.name, "moderated": t.moderated} for t in tags]

        async def send(self, text: Any = None, opts: dict[str, Any] | None = None) -> Any:
            opts = opts or {}
            if isinstance(text, V2Component):
                return await self.send_v2(text)
            if opts.get("components") is not None:
                return await self._send_classic_with_components(text, opts)
            kwargs = _build_classic_kwargs(text, opts)
            sent = await self._raw.send(**kwargs)
            return MessageWrapper(sent, self._bot)

        async def send_embed(self, embed: dict[str, Any] | discord.Embed, text: str | None = None, opts: dict[str, Any] | None = None) -> MessageWrapper:
            merged = dict(opts or {})
            merged["embed"] = embed
            return await self.send(text, merged)

        async def _send_classic_with_components(self, text: Any, opts: dict[str, Any]) -> MessageWrapper:
            payloads, files = self._bot._prepare_v2(opts["components"], allow_v2_flag=False)
            data = self._bot._build_raw_message_data(text, opts, components=payloads)
            route = Route("POST", "/channels/{channel_id}/messages", channel_id=int(self.id))
            result = await self._bot._http_send_v2(route, data, files)
            msg = await self._raw.fetch_message(int(result["id"]))
            return MessageWrapper(msg, self._bot)

        async def send_v2(self, components: V2Component | list[Any]) -> Any:
            root_payloads, files = self._bot._prepare_v2(components)
            return await self._bot._send_channel_v2(int(self.id), root_payloads, files)

        async def send_auto(self, content: Any, opts: dict[str, Any] | None = None) -> Any:
            """Auto-dispatch V2Component -> send_v2, Embed/dict/str -> classic send."""
            opts = opts or {}
            if isinstance(content, V2Component) or (isinstance(content, list) and content and isinstance(content[0], V2Component)):
                if opts.get("embed") or opts.get("embeds"):
                    raise ValueError("Discord Components V2 cannot be mixed with embeds on the same message.")
                return await self.send_v2(content)
            if isinstance(content, dict) and any(k in content for k in ("title", "description", "fields")):
                return await self.send_embed(content, opts=opts)
            return await self.send(content, opts)

        async def typing(self) -> None:
            await self._raw.typing()

        async def edit(self, opts: dict[str, Any]) -> ChannelWrapper:
            kwargs: dict[str, Any] = {}
            if opts.get("name") is not None:
                kwargs["name"] = str(opts["name"])[:100]
            if opts.get("topic") is not None:
                kwargs["topic"] = str(opts["topic"])
            if opts.get("slowmode") is not None:
                kwargs["slowmode_delay"] = int(opts["slowmode"])
            if opts.get("nsfw") is not None:
                kwargs["nsfw"] = bool(opts["nsfw"])
            if opts.get("archived") is not None:
                kwargs["archived"] = bool(opts["archived"])
            if opts.get("locked") is not None:
                kwargs["locked"] = bool(opts["locked"])
            if opts.get("user_limit") is not None:
                kwargs["user_limit"] = int(opts["user_limit"])
            updated = await self._raw.edit(**kwargs)
            return ChannelWrapper(updated or self._raw, self._bot)

        async def delete(self, reason: str | None = None) -> None:
            await self._raw.delete(reason=reason)

        async def set_permissions(self, target_id: str | int, perms: dict[str, Any], target_type: str = "role") -> None:
            guild = getattr(self._raw, "guild", None)
            if guild is None:
                raise RuntimeError("set_permissions is only supported on guild channels.")
            target = guild.get_member(int(target_id)) if target_type == "member" else guild.get_role(int(target_id))
            if target is None:
                target = guild.get_role(int(target_id)) or guild.get_member(int(target_id))
            if target is None:
                raise ValueError(f"Permission target not found in guild: {target_id}")
            await self._raw.set_permissions(target, overwrite=_parse_permissions_overwrite(perms))

        async def create_invite(self, max_age: int = 86400, max_uses: int = 0, unique: bool = True) -> dict[str, Any]:
            inv = await self._raw.create_invite(max_age=int(max_age), max_uses=int(max_uses), unique=bool(unique))
            return {"code": inv.code, "url": inv.url, "max_age": inv.max_age, "max_uses": inv.max_uses}

        async def create_webhook(self, name: str, reason: str | None = None) -> dict[str, Any]:
            wh = await self._raw.create_webhook(name=str(name)[:80], reason=reason)
            return {"id": str(wh.id), "name": wh.name, "url": wh.url}

        async def set_voice_status(self, text: str) -> None:
            route = Route("PUT", "/channels/{channel_id}/voice-status", channel_id=int(self.id))
            await self._bot.client.http.request(route, json={"status": str(text)[:500]})

        async def clear_voice_status(self) -> None:
            await self.set_voice_status("")

        async def create_forum_post(self, name: str, content: Any = None, opts: dict[str, Any] | None = None) -> ChannelWrapper:
            opts = opts or {}
            kwargs: dict[str, Any] = {"name": str(name)[:100]}
            if content is not None:
                kwargs["content"] = str(content)
            if opts.get("embed") is not None:
                kwargs["embed"] = _coerce_embed(opts["embed"])
            if opts.get("applied_tags"):
                kwargs["applied_tags"] = [discord.Object(id=int(t)) for t in opts["applied_tags"]]
            if opts.get("auto_archive_minutes"):
                kwargs["auto_archive_duration"] = int(opts["auto_archive_minutes"])
            thread_with_message = await self._raw.create_thread(**kwargs)
            thread = thread_with_message.thread if hasattr(thread_with_message, "thread") else thread_with_message
            return ChannelWrapper(thread, self._bot)

        async def create_thread(self, name: str, auto_archive_minutes: int = 1440, private: bool = False) -> ChannelWrapper:
            kwargs: dict[str, Any] = {
                "name": str(name)[:100],
                "auto_archive_duration": int(auto_archive_minutes),
            }
            if private:
                kwargs["type"] = discord.ChannelType.private_thread
            thread = await self._raw.create_thread(**kwargs)
            return ChannelWrapper(thread, self._bot)

        async def archive(self, locked: bool | None = None) -> None:
            kwargs: dict[str, Any] = {"archived": True}
            if locked is not None:
                kwargs["locked"] = bool(locked)
            await self._raw.edit(**kwargs)

        async def unarchive(self) -> None:
            await self._raw.edit(archived=False)

        async def add_thread_member(self, user_id: str | int) -> None:
            await self._raw.add_user(discord.Object(id=int(user_id)))

        async def remove_thread_member(self, user_id: str | int) -> None:
            await self._raw.remove_user(discord.Object(id=int(user_id)))

        async def fetch_pins(self) -> list[MessageWrapper]:
            pins = await self._raw.pins()
            return [MessageWrapper(m, self._bot) for m in pins]

        async def fetch_history(self, limit: int = 20) -> list[MessageWrapper]:
            msgs: list[MessageWrapper] = []
            async for m in self._raw.history(limit=max(1, min(100, int(limit)))):
                msgs.append(MessageWrapper(m, self._bot))
            return msgs

        async def purge(self, limit: int = 10) -> int:
            deleted = await self._raw.purge(limit=max(1, min(100, int(limit))))
            return len(deleted)

        async def fetch_message(self, message_id: str | int) -> MessageWrapper:
            msg = await self._raw.fetch_message(int(message_id))
            return MessageWrapper(msg, self._bot)

        async def edit_message(self, message_id: str | int, text: Any = None, opts: dict[str, Any] | None = None) -> MessageWrapper:
            msg = await self._raw.fetch_message(int(message_id))
            return await MessageWrapper(msg, self._bot).edit(text, opts)

    class MessageWrapper:
        def __init__(self, msg: discord.Message, bot_wrap: BotWrapper) -> None:
            self._raw = msg
            self._bot = bot_wrap
            self.id: str = str(msg.id)
            self.content: str = msg.content
            self.jump_url: str = msg.jump_url
            self.author = UserWrapper(msg.author, bot_wrap)
            self.channel = ChannelWrapper(msg.channel, bot_wrap)
            self.guild: GuildWrapper | None = GuildWrapper(msg.guild, bot_wrap) if msg.guild else None
            self.guild_id: str | None = str(msg.guild.id) if msg.guild else None
            self.is_bot: bool = msg.author.bot
            self.pinned: bool = msg.pinned
            self.mentions: list[UserWrapper] = [UserWrapper(u, bot_wrap) for u in msg.mentions]
            self.attachments: list[dict[str, Any]] = [
                {
                    "id": str(a.id),
                    "name": a.filename,
                    "url": a.url,
                    "size": a.size,
                    "content_type": a.content_type,
                }
                for a in msg.attachments
            ]
            self.embeds: list[dict[str, Any]] = [e.to_dict() for e in msg.embeds]

        async def reply(self, text: Any = None, opts: dict[str, Any] | None = None) -> Any:
            opts = opts or {}
            if isinstance(text, V2Component):
                return await self.reply_v2(text)
            if opts.get("components") is not None:
                payloads, files = self._bot._prepare_v2(opts["components"], allow_v2_flag=False)
                data = self._bot._build_raw_message_data(text, opts, components=payloads)
                data["message_reference"] = {"message_id": self._raw.id}
                route = Route("POST", "/channels/{channel_id}/messages", channel_id=self._raw.channel.id)
                result = await self._bot._http_send_v2(route, data, files)
                msg = await self._raw.channel.fetch_message(int(result["id"]))
                return MessageWrapper(msg, self._bot)
            kwargs = _build_classic_kwargs(text, opts)
            sent = await self._raw.reply(**kwargs)
            return MessageWrapper(sent, self._bot)

        async def reply_embed(self, embed: dict[str, Any] | discord.Embed, text: str | None = None, opts: dict[str, Any] | None = None) -> MessageWrapper:
            merged = dict(opts or {})
            merged["embed"] = embed
            return await self.reply(text, merged)

        async def reply_v2(self, components: V2Component | list[Any]) -> Any:
            root_payloads, files = self._bot._prepare_v2(components)
            return await self._bot._send_channel_v2(
                self._raw.channel.id,
                root_payloads,
                files,
                reply_to=self._raw.id,
            )

        async def edit(self, text: Any = None, opts: dict[str, Any] | None = None) -> MessageWrapper:
            opts = opts or {}
            if opts.get("components") is not None or opts.get("clear_components"):
                comps: list[dict[str, Any]] | None
                files: list[Any] = []
                if opts.get("clear_components"):
                    comps = []
                else:
                    comps, files = self._bot._prepare_v2(opts["components"], allow_v2_flag=False)
                data = self._bot._build_raw_message_data(text, opts, components=comps)
                if opts.get("clear_embeds"):
                    data["embeds"] = []
                route = Route(
                    "PATCH",
                    "/channels/{channel_id}/messages/{message_id}",
                    channel_id=self._raw.channel.id,
                    message_id=self._raw.id,
                )
                result = await self._bot._http_send_v2(route, data, files)
                msg = await self._raw.channel.fetch_message(int(result["id"]))
                return MessageWrapper(msg, self._bot)

            kwargs = _build_classic_kwargs(text, opts, is_edit=True)
            edited = await self._raw.edit(**kwargs)
            return MessageWrapper(edited, self._bot)

        async def edit_v2(self, components: V2Component | list[Any]) -> Any:
            root_payloads, files = self._bot._prepare_v2(components)
            route = Route(
                "PATCH",
                "/channels/{channel_id}/messages/{message_id}",
                channel_id=self._raw.channel.id,
                message_id=self._raw.id,
            )
            return await self._bot._http_send_v2(
                route,
                {"flags": IS_COMPONENTS_V2, "components": root_payloads},
                files,
            )

        async def start_thread(self, name: str, auto_archive_minutes: int = 1440) -> ChannelWrapper:
            thread = await self._raw.create_thread(name=str(name)[:100], auto_archive_duration=int(auto_archive_minutes))
            return ChannelWrapper(thread, self._bot)

        async def publish(self) -> None:
            await self._raw.publish()

        async def suppress_embeds(self, suppress: bool = True) -> None:
            await self._raw.edit(suppress=bool(suppress))

        async def end_poll(self) -> None:
            if hasattr(self._raw, "end_poll"):
                await self._raw.end_poll()
            else:
                route = Route(
                    "POST",
                    "/channels/{channel_id}/polls/{message_id}/expire",
                    channel_id=self._raw.channel.id,
                    message_id=self._raw.id,
                )
                await self._bot.client.http.request(route)

        def get_poll_results(self) -> dict[str, Any] | None:
            poll = getattr(self._raw, "poll", None)
            if poll is None:
                return None
            return {
                "question": str(poll.question),
                "total_votes": poll.total_votes,
                "is_finalized": poll.is_finalized(),
                "answers": [
                    {"id": a.id, "text": str(a.text), "votes": a.vote_count}
                    for a in poll.answers
                ],
            }

        async def react(self, emoji: str) -> None:
            api_str = _emoji_to_api_str(emoji)
            if api_str:
                await self._raw.add_reaction(api_str)

        async def clear_reactions(self, emoji: str | None = None) -> None:
            if emoji is None:
                await self._raw.clear_reactions()
            else:
                api_str = _emoji_to_api_str(emoji)
                if api_str:
                    await self._raw.clear_reaction(api_str)

        async def delete(self) -> None:
            await self._raw.delete()

        async def pin(self, reason: str | None = None) -> None:
            await self._raw.pin(reason=reason)

        async def unpin(self, reason: str | None = None) -> None:
            await self._raw.unpin(reason=reason)

    class ReactionEventWrapper:
        def __init__(self, payload: discord.RawReactionActionEvent, bot_wrap: BotWrapper) -> None:
            self._raw = payload
            self.emoji: str = str(payload.emoji)
            self.message_id: str = str(payload.message_id)
            self.channel_id: str = str(payload.channel_id)
            self.guild_id: str | None = str(payload.guild_id) if payload.guild_id else None
            self.user_id: str = str(payload.user_id)
            self.user: UserWrapper | None = UserWrapper(payload.member, bot_wrap) if payload.member else None

    class ContextWrapper:
        """Unified context across Prefix commands, Slash commands, Context Menus, Components, and Modals."""

        def __init__(
            self,
            source: commands.Context | discord.Interaction,
            bot_wrap: BotWrapper,
            custom_id: str | None = None,
            values: list[str] | None = None,
            fields: dict[str, Any] | None = None,
            resolved: dict[str, Any] | None = None,
        ) -> None:
            self._raw = source
            self._bot = bot_wrap
            self.is_interaction = isinstance(source, discord.Interaction)
            self.author = UserWrapper(source.user if self.is_interaction else source.author, bot_wrap)
            self.channel = ChannelWrapper(source.channel, bot_wrap)
            guild_obj = source.guild if getattr(source, "guild", None) else None
            self.guild: GuildWrapper | None = GuildWrapper(guild_obj, bot_wrap) if guild_obj else None
            self.guild_id: str | None = (
                str(source.guild_id) if self.is_interaction and source.guild_id else (str(guild_obj.id) if guild_obj else None)
            )
            self.is_guild: bool = guild_obj is not None
            self.is_dm: bool = guild_obj is None
            self.locale: str = str(getattr(source, "locale", "en-US")) if self.is_interaction else "en-US"
            self.custom_id = custom_id
            self.values = values or []
            self.fields = fields or {}
            self.resolved = resolved or {}
            self._responded: bool = False
            self._deferred: bool = False
            self._deferred_update: bool = False
            self._deferred_ephemeral: bool = False

        @property
        def has_responded(self) -> bool:
            if not self.is_interaction:
                return False
            return self._responded or self._raw.response.is_done()

        def field(self, key: str, default: Any = "") -> Any:
            return self.fields.get(key, default)

        async def defer(self, ephemeral: bool = False) -> None:
            if self.is_interaction and not self.has_responded:
                self._deferred_ephemeral = bool(ephemeral)
                await self._raw.response.defer(ephemeral=self._deferred_ephemeral)
                self._responded = True
                self._deferred = True

        async def defer_update(self) -> None:
            if self.is_interaction and not self.has_responded:
                await self._raw.response.defer()
                self._responded = True
                self._deferred_update = True

        async def reply(self, text: Any = None, ephemeral: bool = False, opts: dict[str, Any] | None = None) -> Any:
            opts = opts or {}
            if isinstance(text, V2Component):
                return await self.send_v2(text, ephemeral=ephemeral)

            # Classic message with interactive components needs raw HTTP route to bypass View
            if opts.get("components") is not None:
                if not self.is_interaction:
                    return await ChannelWrapper(self._raw.channel, self._bot).send(text, opts)
                payloads, files = self._bot._prepare_v2(opts["components"], allow_v2_flag=False)
                is_ephemeral = bool(ephemeral) or self._deferred_ephemeral
                data = self._bot._build_raw_message_data(text, opts, components=payloads, ephemeral=is_ephemeral)
                return await self._send_raw_interaction_response(data, files, response_type=4)

            kwargs = _build_classic_kwargs(text, opts)
            if not self.is_interaction:
                sent = await self._raw.send(**kwargs)
                return MessageWrapper(sent, self._bot)

            if not self.has_responded:
                kwargs["ephemeral"] = bool(ephemeral)
                await self._raw.response.send_message(**kwargs)
                self._responded = True
                return None
            if self._deferred:
                self._deferred = False
                kwargs.pop("tts", None)
                kwargs.pop("silent", None)
                kwargs.pop("delete_after", None)
                msg = await self._raw.edit_original_response(**kwargs)
                return MessageWrapper(msg, self._bot)
            kwargs["ephemeral"] = bool(ephemeral)
            kwargs["wait"] = True
            msg = await self._raw.followup.send(**kwargs)
            return MessageWrapper(msg, self._bot)

        async def reply_embed(
            self,
            embed: dict[str, Any] | discord.Embed,
            text: str | None = None,
            ephemeral: bool = False,
            opts: dict[str, Any] | None = None,
        ) -> Any:
            merged = dict(opts or {})
            merged["embed"] = embed
            return await self.reply(text, ephemeral=ephemeral, opts=merged)

        async def ephemeral_reply(self, text: Any = None, opts: dict[str, Any] | None = None) -> Any:
            return await self.reply(text, ephemeral=True, opts=opts)

        async def edit(self, text: Any = None, opts: dict[str, Any] | None = None) -> Any:
            opts = opts or {}
            if not self.is_interaction:
                raise RuntimeError("edit() is only available inside interactions.")
            if opts.get("components") is not None or opts.get("clear_components"):
                comps: list[dict[str, Any]] = [] if opts.get("clear_components") else self._bot._prepare_v2(opts["components"], allow_v2_flag=False)[0]
                files: list[Any] = [] if opts.get("clear_components") else self._bot._prepare_v2(opts["components"], allow_v2_flag=False)[1]
                data = self._bot._build_raw_message_data(text, opts, components=comps)
                if opts.get("clear_embeds"):
                    data["embeds"] = []
                route = Route(
                    "PATCH",
                    "/webhooks/{application_id}/{interaction_token}/messages/@original",
                    application_id=self._bot.client.application_id,
                    interaction_token=self._raw.token,
                )
                return await self._bot._http_send_v2(route, data, files)
            kwargs = _build_classic_kwargs(text, opts, is_edit=True)
            edited = await self._raw.edit_original_response(**kwargs)
            return MessageWrapper(edited, self._bot)

        async def update_classic(self, text: Any = None, opts: dict[str, Any] | None = None) -> Any:
            """Update the component message (type 7) with plain text, embeds, and/or classic components."""
            opts = opts or {}
            if not self.is_interaction:
                raise RuntimeError("update_classic() is only available inside component interactions.")
            comps: list[dict[str, Any]] | None = None
            files: list[Any] = []
            if opts.get("clear_components"):
                comps = []
            elif opts.get("components") is not None:
                comps, files = self._bot._prepare_v2(opts["components"], allow_v2_flag=False)
            data = self._bot._build_raw_message_data(text, opts, components=comps)
            if opts.get("clear_embeds"):
                data["embeds"] = []
            return await self._send_raw_interaction_response(data, files, response_type=7)

        async def delete_message(self) -> None:
            if self.is_interaction:
                await self._raw.delete_original_response()
            elif hasattr(self._raw, "message") and self._raw.message:
                await self._raw.message.delete()

        async def fetch_original(self) -> MessageWrapper:
            if not self.is_interaction:
                raise RuntimeError("fetch_original() is only available inside interactions.")
            msg = await self._raw.original_response()
            return MessageWrapper(msg, self._bot)

        async def _send_raw_interaction_response(self, data: dict[str, Any], files: list[Any], *, response_type: int) -> Any:
            if not self.has_responded:
                route = Route(
                    "POST",
                    "/interactions/{interaction_id}/{interaction_token}/callback",
                    interaction_id=self._raw.id,
                    interaction_token=self._raw.token,
                )
                result = await self._bot._http_send_v2(route, {"type": response_type, "data": data}, files)
                self._responded = True
                return result
            if self._deferred or self._deferred_update or response_type == 7:
                self._deferred = False
                self._deferred_update = False
                route = Route(
                    "PATCH",
                    "/webhooks/{application_id}/{interaction_token}/messages/@original",
                    application_id=self._bot.client.application_id,
                    interaction_token=self._raw.token,
                )
                return await self._bot._http_send_v2(route, data, files)
            route = Route(
                "POST",
                "/webhooks/{application_id}/{interaction_token}",
                application_id=self._bot.client.application_id,
                interaction_token=self._raw.token,
            )
            return await self._bot._http_send_v2(route, data, files, params={"wait": "true"})

        async def send_v2(self, components: V2Component | list[Any], ephemeral: bool = False) -> Any:
            root_payloads, files = self._bot._prepare_v2(components)
            if not self.is_interaction:
                return await self._bot._send_channel_v2(self._raw.channel.id, root_payloads, files)
            is_ephemeral = bool(ephemeral) or self._deferred_ephemeral
            flags = IS_COMPONENTS_V2 | (EPHEMERAL_FLAG if is_ephemeral else 0)
            data: dict[str, Any] = {"flags": flags, "components": root_payloads}
            return await self._send_raw_interaction_response(data, files, response_type=4)

        async def reply_v2(self, components: V2Component | list[Any], ephemeral: bool = False) -> Any:
            return await self.send_v2(components, ephemeral=ephemeral)

        async def followup_v2(self, components: V2Component | list[Any], ephemeral: bool = False) -> Any:
            root_payloads, files = self._bot._prepare_v2(components)
            if not self.is_interaction:
                return await self._bot._send_channel_v2(self._raw.channel.id, root_payloads, files)
            flags = IS_COMPONENTS_V2 | (EPHEMERAL_FLAG if ephemeral else 0)
            route = Route(
                "POST",
                "/webhooks/{application_id}/{interaction_token}",
                application_id=self._bot.client.application_id,
                interaction_token=self._raw.token,
            )
            return await self._bot._http_send_v2(
                route,
                {"flags": flags, "components": root_payloads},
                files,
                params={"wait": "true"},
            )

        async def update_v2(self, components: V2Component | list[Any]) -> Any:
            root_payloads, files = self._bot._prepare_v2(components)
            if not self.is_interaction:
                raise RuntimeError("update_v2() is only available inside component interactions.")
            data: dict[str, Any] = {"flags": IS_COMPONENTS_V2, "components": root_payloads}
            return await self._send_raw_interaction_response(data, files, response_type=7)

        async def show_modal(self, modal: ModalDef) -> None:
            if not self.is_interaction:
                raise RuntimeError("show_modal() is only available inside interactions.")
            if self.has_responded:
                raise RuntimeError("Cannot call show_modal() after defer() or another response has already been sent.")
            if modal.on_submit is not None:
                self._bot._register_inline_modal(modal.custom_id, modal.on_submit)
            route = Route(
                "POST",
                "/interactions/{interaction_id}/{interaction_token}/callback",
                interaction_id=self._raw.id,
                interaction_token=self._raw.token,
            )
            await self._bot.client.http.request(route, json={"type": 9, "data": modal.payload})
            self._responded = True

    def _wrap_value(val: Any, bot_wrap: BotWrapper) -> Any:
        if isinstance(val, (discord.Member, discord.User)):
            return UserWrapper(val, bot_wrap)
        if isinstance(val, discord.abc.GuildChannel):
            return ChannelWrapper(val, bot_wrap)
        if isinstance(val, discord.Role):
            return {"id": str(val.id), "name": val.name, "mention": val.mention, "color": f"#{val.color.value:06x}"}
        if isinstance(val, discord.Attachment):
            return {"id": str(val.id), "name": val.filename, "url": val.url, "size": val.size, "content_type": val.content_type}
        if isinstance(val, discord.Message):
            return MessageWrapper(val, bot_wrap)
        return val

    class BotWrapper:
        def __init__(self, prefix: str = "!", opts: dict[str, Any] | bool = False) -> None:
            if isinstance(opts, bool):
                config: dict[str, Any] = {"intents": {"message_content": opts}}
            else:
                config = dict(opts or {})
                intent_opts = config.get("intents", config)
                config["intents"] = intent_opts

            self.validate_v2: bool = bool(config.get("validate_v2", True))
            self.max_inline_callbacks: int = int(config.get("max_inline_callbacks", MAX_INLINE_CALLBACKS))

            attached = getattr(interp, "_attached_discord_bot", None)
            if attached is not None:
                # Plugin mode: reuse host commands.Bot without replacing its event methods
                self.client = attached
                self._is_attached = True
            else:
                intents = discord.Intents.default()
                intent_opts = config.get("intents", {})
                if intent_opts.get("message_content"):
                    intents.message_content = True
                    print("[lun:warn] Privileged intent 'message_content' enabled. Toggle it ON in the Discord Developer Portal.")
                if intent_opts.get("members"):
                    intents.members = True
                    print("[lun:warn] Privileged intent 'members' enabled. Toggle it ON in the Discord Developer Portal.")
                if intent_opts.get("presences"):
                    intents.presences = True
                    print("[lun:warn] Privileged intent 'presences' enabled. Toggle it ON in the Discord Developer Portal.")
                self.client = commands.Bot(command_prefix=prefix, intents=intents, help_command=config.get("help_command", commands.DefaultHelpCommand()))
                self._is_attached = False

            self.handlers: dict[str, list[Any]] = {}
            self.button_handlers: dict[str, Any] = {}
            self.select_handlers: dict[str, Any] = {}
            self.modal_handlers: dict[str, Any] = {}
            self._inline_buttons: OrderedDict[str, Any] = OrderedDict()
            self._inline_selects: OrderedDict[str, Any] = OrderedDict()
            self._inline_modals: OrderedDict[str, Any] = OrderedDict()
            self._slash_commands: dict[str, app_commands.Command] = {}
            self._slash_groups: dict[str, app_commands.Group] = {}
            self._component_waiters: list[tuple[Any, asyncio.Future[ContextWrapper]]] = []
            self._event_waiters: dict[str, list[tuple[Any, asyncio.Future[Any]]]] = {}
            self._cooldowns: dict[str, float] = {}
            self._loop_specs: list[tuple[float, Any]] = []
            self._loop_tasks: list[asyncio.Task[Any]] = []
            self._loops_started: bool = False
            self._in_error_handler: bool = False
            self.sync_guild_id: str | int | None = None
            self.started_at: float = time.time()
            self.user: str = str(self.client.user) if self.client.user else ""

            self._bind_listeners()

        def _bind_listeners(self) -> None:
            # Always use add_listener so host bots keep their own events and process_commands runs once
            self.client.add_listener(self._on_ready, "on_ready")
            self.client.add_listener(self._on_message, "on_message")
            self.client.add_listener(self._on_message_edit, "on_message_edit")
            self.client.add_listener(self._on_message_delete, "on_message_delete")
            self.client.add_listener(self._on_member_join, "on_member_join")
            self.client.add_listener(self._on_member_remove, "on_member_remove")
            self.client.add_listener(self._on_member_update, "on_member_update")
            self.client.add_listener(self._on_raw_reaction_add, "on_raw_reaction_add")
            self.client.add_listener(self._on_raw_reaction_remove, "on_raw_reaction_remove")
            self.client.add_listener(self._on_voice_state_update, "on_voice_state_update")
            self.client.add_listener(self._on_thread_create, "on_thread_create")
            self.client.add_listener(self._on_thread_update, "on_thread_update")
            self.client.add_listener(self._on_thread_delete, "on_thread_delete")
            self.client.add_listener(self._on_channel_create, "on_guild_channel_create")
            self.client.add_listener(self._on_channel_delete, "on_guild_channel_delete")
            self.client.add_listener(self._on_channel_update, "on_guild_channel_update")
            self.client.add_listener(self._on_role_create, "on_guild_role_create")
            self.client.add_listener(self._on_role_delete, "on_guild_role_delete")
            self.client.add_listener(self._on_role_update, "on_guild_role_update")
            self.client.add_listener(self._on_guild_join, "on_guild_join")
            self.client.add_listener(self._on_guild_remove, "on_guild_remove")
            self.client.add_listener(self._on_command_error, "on_command_error")
            self.client.add_listener(self._on_interaction, "on_interaction")

            # Newer/optional discord.py 2.4+ events (harmless if current version does not dispatch them)
            self.client.add_listener(self._on_raw_poll_vote_add, "on_raw_poll_vote_add")
            self.client.add_listener(self._on_raw_poll_vote_remove, "on_raw_poll_vote_remove")
            self.client.add_listener(self._on_automod_action, "on_automod_action")
            self.client.add_listener(self._on_scheduled_event_create, "on_scheduled_event_create")
            self.client.add_listener(self._on_scheduled_event_delete, "on_scheduled_event_delete")
            self.client.add_listener(self._on_entitlement_create, "on_entitlement_create")
            self.client.add_listener(self._on_entitlement_update, "on_entitlement_update")
            self.client.add_listener(self._on_entitlement_delete, "on_entitlement_delete")

        async def _on_ready(self) -> None:
            self.user = str(self.client.user)
            if not self._loops_started:
                self._loops_started = True
                for interval, fn in self._loop_specs:
                    self._loop_tasks.append(asyncio.create_task(self._run_loop(interval, fn)))
            await self._emit("ready", [])

        async def _on_message(self, message: discord.Message) -> None:
            wrapped = MessageWrapper(message, self)
            self._resolve_waiters("message", wrapped)
            await self._emit("message", [wrapped])

        async def _on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
            await self._emit("message_edit", [MessageWrapper(before, self), MessageWrapper(after, self)])

        async def _on_message_delete(self, message: discord.Message) -> None:
            await self._emit("message_delete", [MessageWrapper(message, self)])

        async def _on_member_join(self, member: discord.Member) -> None:
            await self._emit("member_join", [UserWrapper(member, self)])

        async def _on_member_remove(self, member: discord.Member) -> None:
            await self._emit("member_remove", [UserWrapper(member, self)])

        async def _on_member_update(self, before: discord.Member, after: discord.Member) -> None:
            await self._emit("member_update", [UserWrapper(before, self), UserWrapper(after, self)])

        async def _on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
            wrapped = ReactionEventWrapper(payload, self)
            self._resolve_waiters("reaction_add", wrapped)
            await self._emit("reaction_add", [wrapped])

        async def _on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
            await self._emit("reaction_remove", [ReactionEventWrapper(payload, self)])

        async def _on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState) -> None:
            payload = {
                "before_channel_id": str(before.channel.id) if before.channel else None,
                "after_channel_id": str(after.channel.id) if after.channel else None,
                "self_mute": after.self_mute,
                "self_deaf": after.self_deaf,
                "self_stream": after.self_stream,
            }
            await self._emit("voice_state_update", [UserWrapper(member, self), payload])

        async def _on_thread_create(self, thread: discord.Thread) -> None:
            await self._emit("thread_create", [ChannelWrapper(thread, self)])

        async def _on_thread_update(self, before: discord.Thread, after: discord.Thread) -> None:
            await self._emit("thread_update", [ChannelWrapper(before, self), ChannelWrapper(after, self)])

        async def _on_thread_delete(self, thread: discord.Thread) -> None:
            await self._emit("thread_delete", [ChannelWrapper(thread, self)])

        async def _on_channel_create(self, ch: discord.abc.GuildChannel) -> None:
            await self._emit("channel_create", [ChannelWrapper(ch, self)])

        async def _on_channel_delete(self, ch: discord.abc.GuildChannel) -> None:
            await self._emit("channel_delete", [ChannelWrapper(ch, self)])

        async def _on_channel_update(self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel) -> None:
            await self._emit("channel_update", [ChannelWrapper(before, self), ChannelWrapper(after, self)])

        async def _on_role_create(self, role: discord.Role) -> None:
            await self._emit("role_create", [{"id": str(role.id), "name": role.name, "guild_id": str(role.guild.id)}])

        async def _on_role_delete(self, role: discord.Role) -> None:
            await self._emit("role_delete", [{"id": str(role.id), "name": role.name, "guild_id": str(role.guild.id)}])

        async def _on_role_update(self, before: discord.Role, after: discord.Role) -> None:
            await self._emit("role_update", [{"id": str(after.id), "old_name": before.name, "name": after.name, "guild_id": str(after.guild.id)}])

        async def _on_guild_join(self, guild: discord.Guild) -> None:
            await self._emit("guild_join", [GuildWrapper(guild, self)])

        async def _on_guild_remove(self, guild: discord.Guild) -> None:
            await self._emit("guild_remove", [GuildWrapper(guild, self)])

        async def _on_raw_poll_vote_add(self, payload: Any) -> None:
            await self._emit("poll_vote_add", [{
                "user_id": str(getattr(payload, "user_id", "")),
                "message_id": str(getattr(payload, "message_id", "")),
                "channel_id": str(getattr(payload, "channel_id", "")),
                "answer_id": getattr(payload, "answer_id", None),
            }])

        async def _on_raw_poll_vote_remove(self, payload: Any) -> None:
            await self._emit("poll_vote_remove", [{
                "user_id": str(getattr(payload, "user_id", "")),
                "message_id": str(getattr(payload, "message_id", "")),
                "channel_id": str(getattr(payload, "channel_id", "")),
                "answer_id": getattr(payload, "answer_id", None),
            }])

        async def _on_automod_action(self, execution: Any) -> None:
            await self._emit("automod_action", [{
                "guild_id": str(getattr(execution, "guild_id", "")),
                "user_id": str(getattr(execution, "user_id", "")),
                "rule_id": str(getattr(execution, "rule_id", "")),
                "content": getattr(execution, "content", ""),
            }])

        async def _on_scheduled_event_create(self, event: Any) -> None:
            await self._emit("scheduled_event_create", [{"id": str(event.id), "name": event.name, "guild_id": str(event.guild_id)}])

        async def _on_scheduled_event_delete(self, event: Any) -> None:
            await self._emit("scheduled_event_delete", [{"id": str(event.id), "name": event.name, "guild_id": str(event.guild_id)}])

        async def _on_entitlement_create(self, ent: Any) -> None:
            await self._emit("entitlement_create", [{"id": str(ent.id), "sku_id": str(ent.sku_id), "user_id": str(ent.user_id)}])

        async def _on_entitlement_update(self, ent: Any) -> None:
            await self._emit("entitlement_update", [{"id": str(ent.id), "sku_id": str(ent.sku_id), "user_id": str(ent.user_id)}])

        async def _on_entitlement_delete(self, ent: Any) -> None:
            await self._emit("entitlement_delete", [{"id": str(ent.id), "sku_id": str(ent.sku_id), "user_id": str(ent.user_id)}])

        async def _on_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
            await self._handle_error(error, ContextWrapper(ctx, self))

        async def _on_interaction(self, interaction: discord.Interaction) -> None:
            data = interaction.data or {}
            resolved = data.get("resolved") or {}
            base_ctx = ContextWrapper(interaction, self, resolved=resolved)
            await self._emit("interaction", [base_ctx])

            if interaction.type == discord.InteractionType.component:
                cid = str(data.get("custom_id", ""))
                ctype = data.get("component_type")
                vals = [str(v) for v in data.get("values", [])]
                comp_ctx = ContextWrapper(interaction, self, custom_id=cid, values=vals, resolved=resolved)

                # Notify active awaiters (confirm / paginate / wait_for_component) first
                matched_waiter = False
                for pred, fut in list(self._component_waiters):
                    if fut.done():
                        self._component_waiters.remove((pred, fut))
                        continue
                    try:
                        ok = bool(pred(comp_ctx)) if callable(pred) else (cid == str(pred))
                    except Exception:
                        ok = False
                    if ok:
                        self._component_waiters.remove((pred, fut))
                        fut.set_result(comp_ctx)
                        matched_waiter = True
                        break
                if matched_waiter:
                    return

                if ctype == 2:
                    cb = _match_handler(self.button_handlers, self._inline_buttons, cid)
                    if cb:
                        await self._safe_call(cb, [comp_ctx])
                elif ctype in (3, 5, 6, 7, 8):
                    cb = _match_handler(self.select_handlers, self._inline_selects, cid)
                    if cb:
                        await self._safe_call(cb, [comp_ctx])

            elif interaction.type == discord.InteractionType.modal_submit:
                cid = str(data.get("custom_id", ""))
                fields = _extract_modal_fields(data.get("components", []), resolved)
                cb = _match_handler(self.modal_handlers, self._inline_modals, cid)
                if cb:
                    await self._safe_call(cb, [ContextWrapper(interaction, self, custom_id=cid, fields=fields, resolved=resolved)])

        def _resolve_waiters(self, event_name: str, payload: Any) -> None:
            waiters = self._event_waiters.get(event_name)
            if not waiters:
                return
            for pred, fut in list(waiters):
                if fut.done():
                    waiters.remove((pred, fut))
                    continue
                try:
                    ok = True if pred is None else bool(pred(payload))
                except Exception:
                    ok = False
                if ok:
                    waiters.remove((pred, fut))
                    fut.set_result(payload)

        async def wait_for_component(self, check: Any = None, timeout: float = 60.0) -> ContextWrapper | None:
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[ContextWrapper] = loop.create_future()
            entry = (check or (lambda _ctx: True), fut)
            self._component_waiters.append(entry)
            try:
                return await asyncio.wait_for(fut, timeout=float(timeout))
            except asyncio.TimeoutError:
                return None
            finally:
                if entry in self._component_waiters:
                    self._component_waiters.remove(entry)

        async def wait_for_message(self, check: Any = None, timeout: float = 30.0) -> MessageWrapper | None:
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[MessageWrapper] = loop.create_future()
            entry = (check, fut)
            self._event_waiters.setdefault("message", []).append(entry)
            try:
                return await asyncio.wait_for(fut, timeout=float(timeout))
            except asyncio.TimeoutError:
                return None
            finally:
                waiters = self._event_waiters.get("message", [])
                if entry in waiters:
                    waiters.remove(entry)

        async def wait_for_reaction(self, check: Any = None, timeout: float = 30.0) -> ReactionEventWrapper | None:
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[ReactionEventWrapper] = loop.create_future()
            entry = (check, fut)
            self._event_waiters.setdefault("reaction_add", []).append(entry)
            try:
                return await asyncio.wait_for(fut, timeout=float(timeout))
            except asyncio.TimeoutError:
                return None
            finally:
                waiters = self._event_waiters.get("reaction_add", [])
                if entry in waiters:
                    waiters.remove(entry)

        async def confirm(
            self,
            ctx: ContextWrapper,
            prompt: Any,
            opts: dict[str, Any] | None = None,
        ) -> bool:
            """Interactive Yes/No button dialog supporting Plain Text, Embed, or V2Component."""
            opts = opts or {}
            timeout = float(opts.get("timeout", 45.0))
            author_only = bool(opts.get("author_only", True))
            ephemeral = bool(opts.get("ephemeral", False))
            yes_label = str(opts.get("yes_label", "Confirm"))
            no_label = str(opts.get("no_label", "Cancel"))
            yes_id = _gen_id("cfm_y")
            no_id = _gen_id("cfm_n")

            row = ui_row([
                ui_button(yes_label, {"id": yes_id, "style": "success"}),
                ui_button(no_label, {"id": no_id, "style": "danger"}),
            ])
            disabled_row = ui_row([
                ui_button(yes_label, {"id": yes_id, "style": "secondary", "disabled": True}),
                ui_button(no_label, {"id": no_id, "style": "secondary", "disabled": True}),
            ])

            is_v2 = isinstance(prompt, V2Component) or (isinstance(prompt, list) and prompt and isinstance(prompt[0], V2Component))
            if is_v2:
                base_items = prompt if isinstance(prompt, list) else [prompt]
                await ctx.reply_v2([*base_items, row], ephemeral=ephemeral)
            elif isinstance(prompt, discord.Embed) or (isinstance(prompt, dict) and any(k in prompt for k in ("title", "description", "fields"))):
                await ctx.reply(None, ephemeral=ephemeral, opts={"embed": prompt, "components": [row]})
            else:
                await ctx.reply(str(prompt), ephemeral=ephemeral, opts={"components": [row]})

            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                rem = max(0.1, deadline - time.monotonic())
                click = await self.wait_for_component(lambda c: c.custom_id in (yes_id, no_id), timeout=rem)
                if click is None:
                    break
                if author_only and click.author.id != ctx.author.id:
                    await click.ephemeral_reply("Only the command author can respond to this confirmation.")
                    continue
                confirmed = click.custom_id == yes_id
                if is_v2:
                    await click.update_v2([*(prompt if isinstance(prompt, list) else [prompt]), disabled_row])
                elif isinstance(prompt, (discord.Embed, dict)):
                    await click.update_classic(None, {"embed": prompt, "components": [disabled_row]})
                else:
                    await click.update_classic(str(prompt), {"components": [disabled_row]})
                return confirmed

            return False

        async def paginate(
            self,
            ctx: ContextWrapper,
            pages: list[Any],
            opts: dict[str, Any] | None = None,
        ) -> None:
            """Interactive paginator supporting Plain Text pages, Embed pages, or Components V2 pages."""
            if not pages:
                await ctx.reply("No pages to display.", ephemeral=bool((opts or {}).get("ephemeral", True)))
                return
            opts = opts or {}
            timeout = float(opts.get("timeout", 120.0))
            author_only = bool(opts.get("author_only", True))
            ephemeral = bool(opts.get("ephemeral", False))
            session = _gen_id("pg")
            idx = 0
            total = len(pages)

            def _is_v2_page(p: Any) -> bool:
                return isinstance(p, V2Component) or (isinstance(p, list) and bool(p) and isinstance(p[0], V2Component))

            v2_mode = _is_v2_page(pages[0])

            def _nav_row(cur: int, disabled: bool = False) -> V2Component:
                return ui_row([
                    ui_button("Prev", {"id": f"{session}:prev", "style": "secondary", "disabled": disabled or cur <= 0}),
                    ui_button(f"{cur + 1} / {total}", {"id": f"{session}:idx", "style": "secondary", "disabled": True}),
                    ui_button("Next", {"id": f"{session}:next", "style": "primary", "disabled": disabled or cur >= total - 1}),
                    ui_button("Close", {"id": f"{session}:stop", "style": "danger", "disabled": disabled}),
                ])

            async def _send_page(cur: int, click: ContextWrapper | None = None, disabled: bool = False) -> None:
                page = pages[cur]
                nav = _nav_row(cur, disabled=disabled)
                if v2_mode:
                    body = page if isinstance(page, list) else [page]
                    if click:
                        await click.update_v2([*body, nav])
                    else:
                        await ctx.reply_v2([*body, nav], ephemeral=ephemeral)
                elif isinstance(page, discord.Embed) or (isinstance(page, dict) and any(k in page for k in ("title", "description", "fields"))):
                    if click:
                        await click.update_classic(None, {"embed": page, "components": [nav]})
                    else:
                        await ctx.reply(None, ephemeral=ephemeral, opts={"embed": page, "components": [nav]})
                else:
                    if click:
                        await click.update_classic(str(page), {"components": [nav]})
                    else:
                        await ctx.reply(str(page), ephemeral=ephemeral, opts={"components": [nav]})

            await _send_page(idx)
            if total <= 1:
                return

            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                rem = max(0.1, deadline - time.monotonic())
                click = await self.wait_for_component(lambda c: bool(c.custom_id and c.custom_id.startswith(f"{session}:")), timeout=rem)
                if click is None:
                    break
                if author_only and click.author.id != ctx.author.id:
                    await click.ephemeral_reply("Only the command author can control this paginator.")
                    continue
                action = click.custom_id.split(":", 1)[1] if click.custom_id else ""
                if action == "prev":
                    idx = max(0, idx - 1)
                    await _send_page(idx, click=click)
                elif action == "next":
                    idx = min(total - 1, idx + 1)
                    await _send_page(idx, click=click)
                elif action == "stop":
                    await _send_page(idx, click=click, disabled=True)
                    return

        def _put_lru(self, cache: OrderedDict[str, Any], key: str, value: Any) -> None:
            cache[key] = value
            cache.move_to_end(key)
            while len(cache) > self.max_inline_callbacks:
                cache.popitem(last=False)

        def _register_inline_modal(self, cid: str, cb: Any) -> None:
            self._put_lru(self._inline_modals, cid, cb)

        def _prepare_v2(self, components: V2Component | list[Any], *, allow_v2_flag: bool = True) -> tuple[list[dict[str, Any]], list[Any]]:
            items = components if isinstance(components, list) else [components]
            payloads, btn_cbs, sel_cbs, files = _collect_children(items, allow_text_coerce=allow_v2_flag)
            if self.validate_v2:
                if allow_v2_flag:
                    validate_v2_payload(payloads)
                else:
                    validate_classic_components(payloads)
            for cid, cb in btn_cbs.items():
                self._put_lru(self._inline_buttons, cid, cb)
            for cid, cb in sel_cbs.items():
                self._put_lru(self._inline_selects, cid, cb)
            return payloads, files

        def _build_raw_message_data(
            self,
            text: Any,
            opts: dict[str, Any],
            *,
            components: list[dict[str, Any]] | None = None,
            ephemeral: bool = False,
        ) -> dict[str, Any]:
            data: dict[str, Any] = {}
            if isinstance(text, discord.Embed):
                data["embeds"] = [text.to_dict()]
            elif text is not None:
                data["content"] = str(text)

            if components is not None:
                data["components"] = components

            if opts.get("embed") is not None:
                embed = _coerce_embed(opts["embed"])
                data["embeds"] = [embed.to_dict()]
            elif opts.get("embeds") is not None:
                data["embeds"] = [_coerce_embed(e).to_dict() for e in opts["embeds"]]

            if opts.get("tts"):
                data["tts"] = True
            flags = 0
            if ephemeral:
                flags |= EPHEMERAL_FLAG
            if opts.get("silent"):
                flags |= SUPPRESS_NOTIFICATIONS_FLAG
            if opts.get("suppress_embeds"):
                flags |= SUPPRESS_EMBEDS_FLAG
            if flags:
                data["flags"] = flags
            if opts.get("allowed_mentions") is not None:
                am = opts["allowed_mentions"]
                parse: list[str] = []
                if am.get("everyone"):
                    parse.append("everyone")
                if am.get("users", True):
                    parse.append("users")
                if am.get("roles"):
                    parse.append("roles")
                data["allowed_mentions"] = {"parse": parse, "replied_user": bool(am.get("replied_user", True))}
            return data

        async def _http_send_v2(
            self,
            route: Route,
            payload: dict[str, Any],
            file_paths: list[Any],
            *,
            params: dict[str, Any] | None = None,
        ) -> Any:
            if not file_paths:
                return await self.client.http.request(route, json=payload, params=params)

            discord_files: list[discord.File] = []
            try:
                for raw_path in file_paths:
                    spoiler = False
                    if isinstance(raw_path, dict):
                        spoiler = bool(raw_path.get("spoiler", False))
                        raw_path = raw_path["path"]
                    resolved = _resolve_local_file(str(raw_path))
                    if not resolved.exists():
                        raise FileNotFoundError(f"Attachment file not found: {resolved}")
                    discord_files.append(discord.File(str(resolved), spoiler=spoiler))

                form_data: list[dict[str, Any]] = [
                    {"name": "payload_json", "value": json.dumps(payload, ensure_ascii=False)},
                ]
                for idx, df in enumerate(discord_files):
                    form_data.append({
                        "name": f"files[{idx}]",
                        "value": df.fp,
                        "filename": df.filename,
                        "content_type": "application/octet-stream",
                    })
                return await self.client.http.request(route, form=form_data, files=discord_files, params=params)
            finally:
                for df in discord_files:
                    df.close()

        async def _send_channel_v2(
            self,
            channel_id: int,
            payloads: list[dict[str, Any]],
            file_paths: list[Any],
            reply_to: int | None = None,
        ) -> Any:
            route = Route("POST", "/channels/{channel_id}/messages", channel_id=channel_id)
            body: dict[str, Any] = {"flags": IS_COMPONENTS_V2, "components": payloads}
            if reply_to is not None:
                body["message_reference"] = {"message_id": reply_to}
            return await self._http_send_v2(route, body, file_paths)

        async def raw_request(
            self,
            method: str,
            path: str,
            body: Any = None,
            params: dict[str, Any] | None = None,
        ) -> Any:
            """Low-level REST escape hatch for any new Discord API v10 endpoint."""
            route = Route(method.upper(), path)
            kwargs: dict[str, Any] = {}
            if body is not None:
                kwargs["json"] = body
            if params is not None:
                kwargs["params"] = params
            return await self.client.http.request(route, **kwargs)

        async def send_soundboard_sound(self, channel_id: str | int, sound_id: str | int, source_guild_id: str | int | None = None) -> None:
            payload: dict[str, Any] = {"sound_id": str(sound_id)}
            if source_guild_id is not None:
                payload["source_guild_id"] = str(source_guild_id)
            route = Route("POST", "/channels/{channel_id}/send-soundboard-sound", channel_id=int(channel_id))
            await self.client.http.request(route, json=payload)

        async def list_skus(self) -> Any:
            route = Route("GET", "/applications/{app_id}/skus", app_id=self.client.application_id)
            return await self.client.http.request(route)

        async def list_entitlements(self, opts: dict[str, Any] | None = None) -> Any:
            opts = opts or {}
            params = {k: str(v) for k, v in opts.items() if v is not None}
            route = Route("GET", "/applications/{app_id}/entitlements", app_id=self.client.application_id)
            return await self.client.http.request(route, params=params or None)

        async def consume_entitlement(self, entitlement_id: str | int) -> None:
            route = Route(
                "POST",
                "/applications/{app_id}/entitlements/{entitlement_id}/consume",
                app_id=self.client.application_id,
                entitlement_id=int(entitlement_id),
            )
            await self.client.http.request(route)

        async def _run_loop(self, interval: float, fn: Any) -> None:
            await self.client.wait_until_ready()
            while not self.client.is_closed():
                await self._safe_call(fn, [])
                await asyncio.sleep(max(1.0, float(interval)))

        def check_cooldown(self, key: str, seconds: float) -> float:
            now = time.monotonic()
            if len(self._cooldowns) > 1000:
                self._cooldowns = {k: v for k, v in self._cooldowns.items() if v > now}
            expires_at = self._cooldowns.get(str(key), 0.0)
            if now < expires_at:
                return round(expires_at - now, 2)
            self._cooldowns[str(key)] = now + float(seconds)
            return 0.0

        def cooldown_left(self, key: str) -> float:
            remaining = self._cooldowns.get(str(key), 0.0) - time.monotonic()
            return round(remaining, 2) if remaining > 0 else 0.0

        def slash_group(self, name: str, description: str = "Command group", opts: dict[str, Any] | None = None) -> str:
            normalized = name.lower()
            if not _DISCORD_CMD_NAME_RE.match(normalized):
                raise ValueError(f"Invalid slash group name: {name!r}")
            if normalized not in self._slash_groups:
                grp = app_commands.Group(name=normalized, description=str(description)[:100])
                opts = opts or {}
                if opts.get("guild_only"):
                    grp.guild_only = True
                if opts.get("default_permissions") and isinstance(opts["default_permissions"], dict):
                    grp.default_permissions = discord.Permissions(**{k: bool(v) for k, v in opts["default_permissions"].items()})
                self._slash_groups[normalized] = grp
                self.client.tree.add_command(grp)
            return normalized

        def register_event(self, event: str, handler: LunFunction, spec_args: list[Any] | None = None) -> None:
            spec_args = spec_args or []
            if event == "command":
                cmd_name = str(spec_args[0])
                aliases = list(spec_args[1]) if len(spec_args) > 1 and isinstance(spec_args[1], list) else []

                @self.client.command(name=cmd_name, aliases=aliases)
                async def _prefix_cmd(ctx: commands.Context, *args: str) -> None:
                    await self._safe_call(handler, [ContextWrapper(ctx, self), *args])
            elif event == "slash":
                s_name = str(spec_args[0])
                s_desc = str(spec_args[1]) if len(spec_args) > 1 and spec_args[1] else "LunBOT slash command"
                s_opts = spec_args[2] if len(spec_args) > 2 and isinstance(spec_args[2], dict) else {}
                self._register_slash(s_name, s_desc, s_opts, handler)
            elif event == "slash_sub":
                grp_name = str(spec_args[0]).lower()
                sub_name = str(spec_args[1])
                sub_desc = str(spec_args[2]) if len(spec_args) > 2 and spec_args[2] else "Subcommand"
                sub_opts = spec_args[3] if len(spec_args) > 3 and isinstance(spec_args[3], dict) else {}
                if grp_name not in self._slash_groups:
                    self.slash_group(grp_name, f"{grp_name} commands")
                self._register_slash(sub_name, sub_desc, sub_opts, handler, parent_group=self._slash_groups[grp_name])
            elif event == "autocomplete":
                cmd_key = str(spec_args[0]).lower()
                opt_name = str(spec_args[1])
                self._register_autocomplete(cmd_key, opt_name, handler)
            elif event == "user_menu":
                self._register_context_menu(str(spec_args[0]), handler, kind="user", opts=spec_args[1] if len(spec_args) > 1 else None)
            elif event == "message_menu":
                self._register_context_menu(str(spec_args[0]), handler, kind="message", opts=spec_args[1] if len(spec_args) > 1 else None)
            elif event == "button":
                self.button_handlers[str(spec_args[0])] = handler
            elif event == "select":
                self.select_handlers[str(spec_args[0])] = handler
            elif event == "modal":
                self.modal_handlers[str(spec_args[0])] = handler
            elif event == "loop":
                interval = float(spec_args[0]) if spec_args else 60.0
                self._loop_specs.append((interval, handler))
            else:
                self.handlers.setdefault(event, []).append(handler)

        def _apply_install_context(self, target: Any, opts: dict[str, Any]) -> Any:
            if opts.get("integration_types") and hasattr(app_commands, "allowed_installs"):
                itypes = set(str(x).lower() for x in opts["integration_types"])
                target = app_commands.allowed_installs(guilds="guild" in itypes, users="user" in itypes)(target)
            if opts.get("contexts") and hasattr(app_commands, "allowed_contexts"):
                ctxs = set(str(x).lower() for x in opts["contexts"])
                target = app_commands.allowed_contexts(
                    guilds="guild" in ctxs,
                    dms=("dm" in ctxs or "bot_dm" in ctxs),
                    private_channels=("private" in ctxs or "private_channel" in ctxs),
                )(target)
            if opts.get("guild_only"):
                target = app_commands.guild_only()(target)
            if opts.get("default_permissions") and isinstance(opts["default_permissions"], dict):
                target = app_commands.default_permissions(**{k: bool(v) for k, v in opts["default_permissions"].items()})(target)
            return target

        def _register_context_menu(self, name: str, handler: LunFunction, *, kind: str, opts: dict[str, Any] | None = None) -> None:
            opts = opts or {}

            async def _callback(interaction: discord.Interaction, target: Any) -> None:
                ctx = ContextWrapper(interaction, self)
                await self._safe_call(handler, [ctx, _wrap_value(target, self)])

            if kind == "user":
                _callback.__annotations__ = {"interaction": discord.Interaction, "target": discord.User}
            else:
                _callback.__annotations__ = {"interaction": discord.Interaction, "target": discord.Message}

            _callback = self._apply_install_context(_callback, opts)
            menu = app_commands.ContextMenu(name=str(name)[:32], callback=_callback)
            self.client.tree.add_command(menu)

        def _register_autocomplete(self, cmd_key: str, opt_name: str, handler: Any) -> None:
            cmd = self._slash_commands.get(cmd_key)
            if cmd is None:
                raise KeyError(f"Register slash command {cmd_key!r} before registering autocomplete for {opt_name!r}.")

            async def _ac(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
                ctx = ContextWrapper(interaction, self)
                raw = await interp.invoke(handler, [ctx, str(current)])
                choices: list[app_commands.Choice[str]] = []
                if isinstance(raw, list):
                    for item in raw[:MAX_AUTOCOMPLETE_CHOICES]:
                        if isinstance(item, dict):
                            choices.append(app_commands.Choice(name=str(item["name"])[:100], value=str(item.get("value", item["name"]))[:100]))
                        else:
                            s = str(item)[:100]
                            choices.append(app_commands.Choice(name=s, value=s))
                return choices

            cmd.autocomplete(opt_name)(_ac)

        def _register_slash(
            self,
            name: str,
            description: str,
            options: dict[str, Any],
            handler: LunFunction,
            *,
            parent_group: app_commands.Group | None = None,
        ) -> None:
            normalized = name.lower()
            if not _DISCORD_CMD_NAME_RE.match(normalized):
                raise ValueError(f"Invalid slash command name: {name!r}")

            cmd_meta_keys = {"__meta__", "integration_types", "contexts", "default_permissions", "guild_only", "nsfw"}
            meta: dict[str, Any] = dict(options.get("__meta__", {})) if isinstance(options.get("__meta__"), dict) else {}
            clean_options: dict[str, Any] = {}
            for k, v in options.items():
                if k == "__meta__":
                    continue
                if k in cmd_meta_keys and not isinstance(v, dict):
                    meta[k] = v
                elif k == "default_permissions" and isinstance(v, dict) and "type" not in v:
                    meta[k] = v
                else:
                    clean_options[k] = v

            param_order = [p.name for p in handler.params[1:]]
            defaults: dict[str, Any] = {}
            desc_map: dict[str, str] = {}
            choices_map: dict[str, list[app_commands.Choice]] = {}
            sig_params: list[inspect.Parameter] = [
                inspect.Parameter("interaction", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=discord.Interaction)
            ]
            annotations: dict[str, Any] = {"interaction": discord.Interaction}

            required_items: list[tuple[str, dict[str, Any]]] = []
            optional_items: list[tuple[str, dict[str, Any]]] = []
            for opt_name, cfg in clean_options.items():
                if not isinstance(cfg, dict):
                    cfg = {"type": str(cfg)}
                if cfg.get("required", True):
                    required_items.append((opt_name, cfg))
                else:
                    optional_items.append((opt_name, cfg))

            for opt_name, cfg in required_items + optional_items:
                py_type = TYPE_MAP.get(str(cfg.get("type", "str")).lower(), str)
                is_req = bool(cfg.get("required", True))
                default_val = inspect.Parameter.empty if is_req else cfg.get("default")
                if not is_req:
                    defaults[opt_name] = cfg.get("default")
                sig_params.append(
                    inspect.Parameter(
                        opt_name,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                        default=default_val,
                        annotation=py_type,
                    )
                )
                annotations[opt_name] = py_type
                if cfg.get("description"):
                    desc_map[opt_name] = str(cfg["description"])[:100]
                if cfg.get("choices"):
                    choices_list = []
                    for ch in cfg["choices"]:
                        if isinstance(ch, dict):
                            choices_list.append(app_commands.Choice(name=str(ch["name"])[:100], value=ch["value"]))
                        else:
                            choices_list.append(app_commands.Choice(name=str(ch)[:100], value=ch))
                    choices_map[opt_name] = choices_list

            async def _callback(interaction: discord.Interaction, **kwargs: Any) -> None:
                ctx = ContextWrapper(interaction, self)
                call_args = [ctx] + [_wrap_value(kwargs.get(p, defaults.get(p)), self) for p in param_order]
                await self._safe_call(handler, call_args)

            _callback.__signature__ = inspect.Signature(sig_params)  # type: ignore[attr-defined]
            _callback.__annotations__ = annotations
            if desc_map:
                _callback = app_commands.describe(**desc_map)(_callback)
            if choices_map:
                _callback = app_commands.choices(**choices_map)(_callback)
            _callback = self._apply_install_context(_callback, meta)

            cmd = app_commands.Command(name=normalized, description=str(description)[:100], callback=_callback)
            if meta.get("nsfw"):
                cmd.nsfw = True

            if parent_group is not None:
                parent_group.add_command(cmd)
                self._slash_commands[f"{parent_group.name} {normalized}"] = cmd
            else:
                self.client.tree.add_command(cmd)
                self._slash_commands[normalized] = cmd

        async def _handle_error(self, exc: Exception, ctx: ContextWrapper | None = None) -> None:
            if isinstance(exc, discord.NotFound) and getattr(exc, "code", None) == 10062:
                print("[lun:warn] Interaction expired (10062). Call ctx.defer()/ctx.defer_update() first or check for duplicate bot processes.")
            elif isinstance(exc, discord.Forbidden):
                print(f"[lun:warn] Missing Discord permissions (403): {exc}")
            elif isinstance(exc, discord.HTTPException) and getattr(exc, "code", None) == 50035:
                print(f"[lun:error] Invalid Discord payload (50035): {exc.text}")
            else:
                print(f"[lun:error] {type(exc).__name__}: {exc}")
                traceback.print_exc()

            error_handlers = self.handlers.get("error", [])
            if error_handlers and not self._in_error_handler:
                self._in_error_handler = True
                try:
                    err_info = {
                        "type": type(exc).__name__,
                        "message": str(exc),
                        "code": getattr(exc, "code", None),
                        "ctx": ctx,
                    }
                    for h in error_handlers:
                        await interp.invoke(h, [err_info])
                finally:
                    self._in_error_handler = False

        async def _safe_call(self, fn: Any, args: list[Any]) -> None:
            try:
                await interp.invoke(fn, args)
            except Exception as exc:
                ctx = args[0] if args and isinstance(args[0], ContextWrapper) else None
                await self._handle_error(exc, ctx)

        async def _emit(self, event: str, args: list[Any]) -> None:
            for handler in self.handlers.get(event, []):
                await self._safe_call(handler, args)

        @property
        def latency_ms(self) -> int:
            return round(self.client.latency * 1000) if self.client.latency is not None else 0

        @property
        def uptime_seconds(self) -> int:
            return int(time.time() - self.started_at)

        @property
        def guild_count(self) -> int:
            return len(self.client.guilds)

        @property
        def guilds(self) -> list[GuildWrapper]:
            return [GuildWrapper(g, self) for g in self.client.guilds]

        def get_guild(self, guild_id: str | int) -> GuildWrapper | None:
            g = self.client.get_guild(int(guild_id))
            return GuildWrapper(g, self) if g else None

        def get_channel(self, channel_id: str | int) -> ChannelWrapper | None:
            ch = self.client.get_channel(int(channel_id))
            return ChannelWrapper(ch, self) if ch else None

        def get_user(self, user_id: str | int) -> UserWrapper | None:
            u = self.client.get_user(int(user_id))
            return UserWrapper(u, self) if u else None

        async def fetch_user(self, user_id: str | int) -> UserWrapper:
            u = await self.client.fetch_user(int(user_id))
            return UserWrapper(u, self)

        async def sync_commands(self, guild_id: str | int | None = None) -> int:
            if guild_id:
                guild = discord.Object(id=int(guild_id))
                self.client.tree.copy_global_to(guild=guild)
                synced = await self.client.tree.sync(guild=guild)
                return len(synced)
            synced = await self.client.tree.sync()
            return len(synced)

        async def set_status(self, text: str, kind: str = "playing", status: str = "online") -> None:
            k = kind.lower()
            if k == "watching":
                act: discord.BaseActivity = discord.Activity(type=discord.ActivityType.watching, name=text)
            elif k == "listening":
                act = discord.Activity(type=discord.ActivityType.listening, name=text)
            elif k == "competing":
                act = discord.Activity(type=discord.ActivityType.competing, name=text)
            elif k == "custom":
                act = discord.CustomActivity(name=text)
            else:
                act = discord.Game(name=text)

            status_map = {
                "online": discord.Status.online,
                "idle": discord.Status.idle,
                "dnd": discord.Status.dnd,
                "invisible": discord.Status.invisible,
            }
            await self.client.change_presence(
                status=status_map.get(status.lower(), discord.Status.online),
                activity=act,
            )

        async def webhook(self, url: str, content: Any = None, opts: dict[str, Any] | None = None) -> Any:
            import aiohttp
            opts = opts or {}
            async with aiohttp.ClientSession() as session:
                params: dict[str, str] = {"wait": "true"} if opts.get("wait", True) else {}
                if opts.get("thread_id"):
                    params["thread_id"] = str(opts["thread_id"])
                if opts.get("components") is not None:
                    params["with_components"] = "true"
                    comps, _files = self._prepare_v2(opts["components"], allow_v2_flag=False)
                    data = self._build_raw_message_data(content, opts, components=comps)
                    if opts.get("username"):
                        data["username"] = str(opts["username"])
                    if opts.get("avatar_url"):
                        data["avatar_url"] = str(opts["avatar_url"])
                    async with session.post(url, params=params, json=data) as resp:
                        return await resp.json() if params.get("wait") else None

                wh = discord.Webhook.from_url(url, session=session)
                kwargs: dict[str, Any] = {}
                if isinstance(content, discord.Embed):
                    kwargs["embed"] = content
                elif content is not None:
                    kwargs["content"] = str(content)
                if opts.get("username"):
                    kwargs["username"] = str(opts["username"])
                if opts.get("avatar_url"):
                    kwargs["avatar_url"] = str(opts["avatar_url"])
                if opts.get("embed"):
                    kwargs["embed"] = _coerce_embed(opts["embed"])
                if opts.get("embeds"):
                    kwargs["embeds"] = [_coerce_embed(e) for e in opts["embeds"]]
                if opts.get("silent"):
                    kwargs["silent"] = True
                if opts.get("thread_id"):
                    kwargs["thread"] = discord.Object(id=int(opts["thread_id"]))
                if opts.get("wait", True):
                    kwargs["wait"] = True
                return await wh.send(**kwargs)

        async def webhook_v2(self, url: str, components: V2Component | list[Any], opts: dict[str, Any] | None = None) -> Any:
            """Send Components V2 payload through a Webhook URL (with_components=true)."""
            import aiohttp
            opts = opts or {}
            root_payloads, _files = self._prepare_v2(components)
            body: dict[str, Any] = {"flags": IS_COMPONENTS_V2, "components": root_payloads}
            if opts.get("username"):
                body["username"] = str(opts["username"])
            if opts.get("avatar_url"):
                body["avatar_url"] = str(opts["avatar_url"])
            params = {"wait": "true", "with_components": "true"}
            if opts.get("thread_id"):
                params["thread_id"] = str(opts["thread_id"])
            async with aiohttp.ClientSession() as session:
                async with session.post(url, params=params, json=body) as resp:
                    resp.raise_for_status()
                    return await resp.json()

        async def close(self) -> None:
            for task in self._loop_tasks:
                task.cancel()
            await self.client.close()

        async def start(self, token: str | None = None, sync_guild_id: str | int | None = None) -> None:
            if self._is_attached:
                print("[lun:warn] Bot is attached via lun.attach_to_bot(); ignoring bot.start(). Host bot manages the event loop.")
                return
            resolved_token = token or os.getenv("DISCORD_TOKEN")
            if not resolved_token:
                raise RuntimeError("Missing DISCORD_TOKEN environment variable.")
            raw_gid = str(sync_guild_id).strip() if sync_guild_id is not None else ""
            self.sync_guild_id = raw_gid if raw_gid else None

            async def _setup_hook() -> None:
                if self.sync_guild_id:
                    count = await self.sync_commands(self.sync_guild_id)
                    print(f"[lun] Synced {count} slash command(s) to guild {self.sync_guild_id}")
                else:
                    count = await self.sync_commands()
                    print(f"[lun] Synced {count} global slash command(s)")

            self.client.setup_hook = _setup_hook  # type: ignore[method-assign]
            try:
                async with self.client:
                    await self.client.start(resolved_token)
            finally:
                for task in self._loop_tasks:
                    task.cancel()
                if self._loop_tasks:
                    await asyncio.gather(*self._loop_tasks, return_exceptions=True)

    ui_namespace = {
        # Components V2 layout & media
        "container": ui_container,
        "section": ui_section,
        "text": ui_text,
        "text_display": ui_text,
        "thumbnail": ui_thumbnail,
        "gallery": ui_gallery,
        "separator": ui_separator,
        "file": ui_file,
        "row": ui_row,
        "action_row": ui_row,
        # Interactive buttons & selects
        "button": ui_button,
        "link_button": ui_link_button,
        "premium_button": ui_premium_button,
        "select": ui_select,
        "user_select": lambda placeholder, opts=None: _entity_select(5, placeholder, opts),
        "role_select": lambda placeholder, opts=None: _entity_select(6, placeholder, opts),
        "mentionable_select": lambda placeholder, opts=None: _entity_select(7, placeholder, opts),
        "channel_select": lambda placeholder, opts=None: _entity_select(8, placeholder, opts),
        # Modals (classic + Modal V2 Label controls)
        "modal": ui_modal,
        "input": ui_input,
        "label": ui_label,
        "file_upload": ui_file_upload,
        "radio_group": ui_radio_group,
        "checkbox_group": ui_checkbox_group,
        "checkbox": ui_checkbox,
        # Classic Embeds & Polls
        "embed": ui_embed,
        "embed_preset": ui_embed_preset,
        "poll": ui_poll,
    }

    return {
        "bot": lambda prefix="!", opts=False: BotWrapper(prefix, opts),
        "ui": ui_namespace,
        "fmt": fmt_namespace,
        "has_native_v2": hasattr(discord.ui, "LayoutView"),
        "IS_COMPONENTS_V2": IS_COMPONENTS_V2,
        "EMBED_PRESETS": EMBED_PRESETS,
        "validate_v2": validate_v2_payload,
        "validate_classic": validate_classic_components,
        "validate_modal": validate_modal_payload,
    }
