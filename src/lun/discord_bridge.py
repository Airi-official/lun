from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
import traceback
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import Interpreter, LunFunction

IS_COMPONENTS_V2 = 1 << 15  # Discord API v10 flag for Components V2
EPHEMERAL_FLAG = 1 << 6

# Discord Components V2 limits
MAX_V2_COMPONENTS = 40
MAX_TEXT_DISPLAY_CHARS = 4000
MAX_ACTION_ROW_BUTTONS = 5
MAX_SELECT_OPTIONS = 25
MAX_GALLERY_ITEMS = 10
MAX_BUTTON_LABEL_LEN = 80
MAX_INLINE_CALLBACKS = 2000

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
}

SEPARATOR_SPACING = {
    "small": 1,
    "large": 2,
}

CHANNEL_TYPES = {
    "text": 0,
    "voice": 2,
    "category": 4,
    "announcement": 5,
    "news": 5,
    "stage": 13,
    "forum": 15,
    "media": 16,
}

_CUSTOM_EMOJI_RE = re.compile(r"^<(a?):([a-zA-Z0-9_]{2,32}):([0-9]{17,22})>$")
_KEYCAP_EMOJI_RE = re.compile(r"^[#*0-9]\ufe0f?\u20e3$")
_DISCORD_CMD_NAME_RE = re.compile(r"^[-_\w]{1,32}$")

# Valid Unicode emoji base ranges (excludes plain arrows/symbols such as U+21BA)
_EMOJI_RANGES = (
    (0x1F000, 0x1FAFF),  # Emoticons, pictographs, symbols, flags, shapes
    (0x2600, 0x27BF),    # Misc symbols & dingbats
    (0x2300, 0x23FF),    # Misc technical (clocks, media controls)
    (0x25AA, 0x25FF),    # Geometric shapes used as emoji
    (0x2B00, 0x2BFF),    # Misc symbols & arrows (star, circle, squares)
    (0x2194, 0x21AA),    # Emoji-capable directional arrows
    (0x2934, 0x2935),    # Curved arrows
)
_EMOJI_SINGLETONS = frozenset({
    0x00A9, 0x00AE, 0x203C, 0x2049, 0x2122, 0x2139,
    0x24C2, 0x3030, 0x303D, 0x3297, 0x3299,
})


def _parse_color(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, str) and value.strip().lower() in ("", "none", "null", "transparent"):
        return None
    if isinstance(value, int):
        color = value
    else:
        s = str(value).strip().lstrip("#")
        if s.lower().startswith("0x"):
            s = s[2:]
        color = int(s, 16)
    if not (0 <= color <= 0xFFFFFF):
        raise ValueError(f"Accent color out of range (0x000000 - 0xFFFFFF): {value!r}")
    return color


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
        # Ignore joiners, variation selectors, and skin tone modifiers
        if cp in (0xFE0E, 0xFE0F, 0x200D) or (0x1F3FB <= cp <= 0x1F3FF):
            continue
        # Allow subdivision flag tag sequences only when paired with black flag
        if has_black_flag and (0xE0020 <= cp <= 0xE007F):
            continue
        base_chars.append(cp)

    if not base_chars:
        return False

    for cp in base_chars:
        in_range = any(lo <= cp <= hi for lo, hi in _EMOJI_RANGES)
        if not (in_range or cp in _EMOJI_SINGLETONS):
            return False
    return True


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


@dataclass
class V2Component:
    payload: dict[str, Any]
    button_callbacks: dict[str, Any] = field(default_factory=dict)
    select_callbacks: dict[str, Any] = field(default_factory=dict)
    files: list[str] = field(default_factory=list)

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
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any], list[str]]:
    payloads: list[dict[str, Any]] = []
    btn_cbs: dict[str, Any] = {}
    sel_cbs: dict[str, Any] = {}
    files: list[str] = []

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
            raise TypeError(f"Unsupported Components V2 child: {child!r}")
    return payloads, btn_cbs, sel_cbs, files


def validate_v2_payload(root_components: list[dict[str, Any]]) -> None:
    """Validate common Discord Components V2 constraints before sending to the API."""
    total_nodes = 0
    total_text_chars = 0
    seen_ids: set[str] = set()

    def _visit(node: dict[str, Any]) -> None:
        nonlocal total_nodes, total_text_chars
        total_nodes += 1
        ctype = node.get("type")

        cid = node.get("custom_id")
        if cid is not None:
            cid_str = str(cid)
            if cid_str in seen_ids:
                raise ValueError(f"Duplicate custom_id detected in Components V2 message: {cid_str!r}")
            seen_ids.add(cid_str)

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
            label = str(node.get("label", ""))
            if len(label) > MAX_BUTTON_LABEL_LEN:
                raise ValueError(f"Button label exceeds {MAX_BUTTON_LABEL_LEN} characters: {label!r}")
            if not label and not node.get("emoji"):
                raise ValueError("Button must have either a label or a valid emoji.")
            if node.get("style") == 5 and not str(node.get("url", "")).startswith(("http://", "https://", "discord://")):
                raise ValueError(f"Link button URL must start with http://, https://, or discord://: {node.get('url')!r}")
        elif ctype == 3:  # StringSelect
            opts = node.get("options", [])
            if not (1 <= len(opts) <= MAX_SELECT_OPTIONS):
                raise ValueError(f"StringSelect must have between 1 and {MAX_SELECT_OPTIONS} options (got {len(opts)}).")
        elif ctype == 9:  # Section
            texts = node.get("components", [])
            if not (1 <= len(texts) <= 3):
                raise ValueError(f"Section must contain 1 to 3 TextDisplay items (got {len(texts)}).")
            accessory = node.get("accessory")
            if accessory is not None and accessory.get("type") not in (2, 11):
                raise ValueError("Section accessory must be a Button (type 2) or Thumbnail (type 11).")
            if accessory is not None:
                _visit(accessory)
        elif ctype == 12:  # MediaGallery
            items = node.get("items", [])
            if not (1 <= len(items) <= MAX_GALLERY_ITEMS):
                raise ValueError(f"MediaGallery must have between 1 and {MAX_GALLERY_ITEMS} items (got {len(items)}).")

        for child in node.get("components", []):
            if isinstance(child, dict):
                _visit(child)

    for comp in root_components:
        _visit(comp)

    if total_nodes > MAX_V2_COMPONENTS:
        raise ValueError(f"Components V2 message has {total_nodes} components (Discord limit is {MAX_V2_COMPONENTS}).")
    if total_text_chars > MAX_TEXT_DISPLAY_CHARS:
        raise ValueError(f"Total TextDisplay length is {total_text_chars} chars (Discord limit is {MAX_TEXT_DISPLAY_CHARS}).")


# ---------- Components V2 Builders ----------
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
    return V2Component(
        payload={
            "type": 13,
            "file": {"url": f"attachment://{filename}"},
            "spoiler": bool(spoiler),
        },
        files=[path_or_name],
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
    payload: dict[str, Any] = {
        "type": 2,
        "style": style,
        "disabled": bool(opts.get("disabled", False)),
    }
    if label != "":
        payload["label"] = str(label)
    emoji = _parse_emoji(opts.get("emoji"))
    if emoji:
        payload["emoji"] = emoji
    if not payload.get("label") and not payload.get("emoji"):
        payload["label"] = "Button"

    btn_cbs: dict[str, Any] = {}
    if style == 5:
        payload["url"] = str(opts.get("url", "https://discord.com"))
    else:
        cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("btn"))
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


def ui_select(placeholder: str, options: list[dict[str, Any]], opts: dict[str, Any] | None = None) -> V2Component:
    opts = opts or {}
    cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("sel"))
    built_opts: list[dict[str, Any]] = []
    for opt in options:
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
    cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("esel"))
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


def ui_input(label: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
    opts = opts or {}
    style_val = 2 if str(opts.get("style", "short")).lower() in ("paragraph", "long", "multi") else 1
    cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("inp"))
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
    return {"type": 1, "components": [text_input]}


def ui_modal(title: str, inputs: list[dict[str, Any]], opts: dict[str, Any] | None = None) -> ModalDef:
    opts = opts or {}
    if not (1 <= len(inputs) <= 5):
        raise ValueError(f"Discord modals support 1 to 5 input components (got {len(inputs)}).")
    cid = str(opts.get("id") or opts.get("custom_id") or _gen_id("modal"))
    payload = {
        "custom_id": cid,
        "title": str(title)[:45],
        "components": inputs,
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
    }

    def ui_embed(opts: dict[str, Any]) -> discord.Embed:
        embed = discord.Embed(
            title=opts.get("title"),
            description=opts.get("description"),
            color=_parse_color(opts.get("color")) or discord.Color.blurple(),
            url=opts.get("url"),
        )
        if opts.get("thumbnail"):
            embed.set_thumbnail(url=str(opts["thumbnail"]))
        if opts.get("image"):
            embed.set_image(url=str(opts["image"]))
        if opts.get("footer"):
            embed.set_footer(text=str(opts["footer"]))
        for f in opts.get("fields", []):
            embed.add_field(
                name=str(f["name"]),
                value=str(f["value"]),
                inline=bool(f.get("inline", True)),
            )
        return embed

    class UserWrapper:
        def __init__(self, user: discord.User | discord.Member, bot_wrap: BotWrapper | None = None) -> None:
            self._raw = user
            self._bot = bot_wrap
            self.id: str = str(user.id)
            self.name: str = user.display_name
            self.username: str = user.name
            self.mention: str = user.mention
            self.is_bot: bool = user.bot
            self.avatar_url: str = str(user.display_avatar.url)
            self.created_at: str = user.created_at.isoformat() if user.created_at else ""
            self.joined_at: str | None = (
                user.joined_at.isoformat() if isinstance(user, discord.Member) and user.joined_at else None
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

        async def timeout(self, minutes: float, reason: str | None = None) -> bool:
            if not isinstance(self._raw, discord.Member):
                return False
            until = discord.utils.utcnow() + timedelta(minutes=float(minutes))
            await self._raw.timeout(until, reason=reason)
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
            kwargs: dict[str, Any] = {}
            if text is not None:
                kwargs["content"] = str(text)
            if opts.get("embed") is not None:
                kwargs["embed"] = opts["embed"]
            return await self._raw.send(**kwargs)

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

        def get_channel(self, channel_id: str | int) -> ChannelWrapper | None:
            ch = self._raw.get_channel(int(channel_id))
            return ChannelWrapper(ch, self._bot) if ch else None

        def get_role(self, role_id: str | int) -> dict[str, Any] | None:
            role = self._raw.get_role(int(role_id))
            if not role:
                return None
            return {"id": str(role.id), "name": role.name, "color": f"#{role.color.value:06x}", "mention": role.mention}

        async def create_text_channel(
            self,
            name: str,
            category_id: str | int | None = None,
            topic: str | None = None,
        ) -> ChannelWrapper:
            category = self._raw.get_channel(int(category_id)) if category_id else None
            ch = await self._raw.create_text_channel(
                name=str(name),
                category=category if isinstance(category, discord.CategoryChannel) else None,
                topic=str(topic) if topic else None,
            )
            return ChannelWrapper(ch, self._bot)

    class ChannelWrapper:
        def __init__(self, ch: Any, bot_wrap: BotWrapper) -> None:
            self._raw = ch
            self._bot = bot_wrap
            self.id: str = str(getattr(ch, "id", ""))
            self.name: str = str(getattr(ch, "name", "dm"))

        async def send(self, text: Any = None, opts: dict[str, Any] | None = None) -> MessageWrapper:
            opts = opts or {}
            kwargs: dict[str, Any] = {}
            if text is not None:
                kwargs["content"] = str(text)
            if opts.get("embed") is not None:
                kwargs["embed"] = opts["embed"]
            sent = await self._raw.send(**kwargs)
            return MessageWrapper(sent, self._bot)

        async def send_v2(self, components: V2Component | list[Any]) -> Any:
            root_payloads, files = self._bot._prepare_v2(components)
            return await self._bot._send_channel_v2(int(self.id), root_payloads, files)

        async def purge(self, limit: int = 10) -> int:
            deleted = await self._raw.purge(limit=max(1, min(100, int(limit))))
            return len(deleted)

        async def fetch_message(self, message_id: str | int) -> MessageWrapper:
            msg = await self._raw.fetch_message(int(message_id))
            return MessageWrapper(msg, self._bot)

        async def edit_message(self, message_id: str | int, text: Any = None, opts: dict[str, Any] | None = None) -> MessageWrapper:
            msg = await self._raw.fetch_message(int(message_id))
            opts = opts or {}
            kwargs: dict[str, Any] = {}
            if text is not None:
                kwargs["content"] = str(text)
            if opts.get("embed") is not None:
                kwargs["embed"] = opts["embed"]
            edited = await msg.edit(**kwargs)
            return MessageWrapper(edited, self._bot)

        async def create_thread(self, name: str, auto_archive_minutes: int = 1440) -> ChannelWrapper:
            thread = await self._raw.create_thread(
                name=str(name)[:100],
                auto_archive_duration=int(auto_archive_minutes),
            )
            return ChannelWrapper(thread, self._bot)

    class MessageWrapper:
        def __init__(self, msg: discord.Message, bot_wrap: BotWrapper) -> None:
            self._raw = msg
            self._bot = bot_wrap
            self.id: str = str(msg.id)
            self.content: str = msg.content
            self.author = UserWrapper(msg.author, bot_wrap)
            self.channel = ChannelWrapper(msg.channel, bot_wrap)
            self.guild: GuildWrapper | None = GuildWrapper(msg.guild, bot_wrap) if msg.guild else None
            self.guild_id: str | None = str(msg.guild.id) if msg.guild else None
            self.is_bot: bool = msg.author.bot
            self.mentions: list[UserWrapper] = [UserWrapper(u, bot_wrap) for u in msg.mentions]
            self.attachments: list[dict[str, Any]] = [
                {
                    "name": a.filename,
                    "url": a.url,
                    "size": a.size,
                    "content_type": a.content_type,
                }
                for a in msg.attachments
            ]

        async def reply(self, text: Any = None, opts: dict[str, Any] | None = None) -> MessageWrapper:
            opts = opts or {}
            kwargs: dict[str, Any] = {}
            if text is not None:
                kwargs["content"] = str(text)
            if opts.get("embed") is not None:
                kwargs["embed"] = opts["embed"]
            sent = await self._raw.reply(**kwargs)
            return MessageWrapper(sent, self._bot)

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
            kwargs: dict[str, Any] = {}
            if text is not None:
                kwargs["content"] = str(text)
            if opts.get("embed") is not None:
                kwargs["embed"] = opts["embed"]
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

        async def react(self, emoji: str) -> None:
            parsed = _parse_emoji(emoji)
            if parsed is None:
                return
            if "id" in parsed:
                prefix = "a" if parsed.get("animated") else ""
                await self._raw.add_reaction(f"<{prefix}:{parsed['name']}:{parsed['id']}>")
            else:
                await self._raw.add_reaction(parsed["name"])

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
        """Unified context across Prefix commands, Slash commands, Components V2, and Modals."""

        def __init__(
            self,
            source: commands.Context | discord.Interaction,
            bot_wrap: BotWrapper,
            custom_id: str | None = None,
            values: list[str] | None = None,
            fields: dict[str, str] | None = None,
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
            self.custom_id = custom_id
            self.values = values or []
            self.fields = fields or {}
            # Track raw HTTP callbacks alongside discord.py response state
            self._responded: bool = False
            self._deferred: bool = False
            self._deferred_update: bool = False
            self._deferred_ephemeral: bool = False

        @property
        def has_responded(self) -> bool:
            if not self.is_interaction:
                return False
            return self._responded or self._raw.response.is_done()

        def field(self, key: str, default: str = "") -> str:
            return self.fields.get(key, default)

        async def defer(self, ephemeral: bool = False) -> None:
            if self.is_interaction and not self.has_responded:
                self._deferred_ephemeral = bool(ephemeral)
                await self._raw.response.defer(ephemeral=self._deferred_ephemeral)
                self._responded = True
                self._deferred = True

        async def defer_update(self) -> None:
            """Acknowledge a component click silently (type 6) to avoid 10062 timeouts."""
            if self.is_interaction and not self.has_responded:
                await self._raw.response.defer()
                self._responded = True
                self._deferred_update = True

        async def reply(self, text: Any = None, ephemeral: bool = False, opts: dict[str, Any] | None = None) -> None:
            opts = opts or {}
            kwargs: dict[str, Any] = {}
            if text is not None:
                kwargs["content"] = str(text)
            if opts.get("embed") is not None:
                kwargs["embed"] = opts["embed"]

            if not self.is_interaction:
                await self._raw.send(**kwargs)
                return

            if not self.has_responded:
                kwargs["ephemeral"] = bool(ephemeral)
                await self._raw.response.send_message(**kwargs)
                self._responded = True
            elif self._deferred:
                self._deferred = False
                await self._raw.edit_original_response(**kwargs)
            else:
                kwargs["ephemeral"] = bool(ephemeral)
                await self._raw.followup.send(**kwargs)

        async def edit(self, text: Any = None, opts: dict[str, Any] | None = None) -> None:
            opts = opts or {}
            kwargs: dict[str, Any] = {}
            if text is not None:
                kwargs["content"] = str(text)
            if opts.get("embed") is not None:
                kwargs["embed"] = opts["embed"]
            if not self.is_interaction:
                raise RuntimeError("edit is only available inside interactions.")
            await self._raw.edit_original_response(**kwargs)

        async def delete_message(self) -> None:
            if self.is_interaction:
                await self._raw.delete_original_response()
            elif hasattr(self._raw, "message") and self._raw.message:
                await self._raw.message.delete()

        async def send_v2(self, components: V2Component | list[Any], ephemeral: bool = False) -> Any:
            root_payloads, files = self._bot._prepare_v2(components)
            if not self.is_interaction:
                return await self._bot._send_channel_v2(self._raw.channel.id, root_payloads, files)

            is_ephemeral = bool(ephemeral) or self._deferred_ephemeral
            flags = IS_COMPONENTS_V2 | (EPHEMERAL_FLAG if is_ephemeral else 0)
            data: dict[str, Any] = {"flags": flags, "components": root_payloads}

            if not self.has_responded:
                route = Route(
                    "POST",
                    "/interactions/{interaction_id}/{interaction_token}/callback",
                    interaction_id=self._raw.id,
                    interaction_token=self._raw.token,
                )
                result = await self._bot._http_send_v2(route, {"type": 4, "data": data}, files)
                self._responded = True
                return result

            if self._deferred:
                self._deferred = False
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
            return await self._bot._http_send_v2(route, data, files)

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
            return await self._bot._http_send_v2(route, {"flags": flags, "components": root_payloads}, files)

        async def update_v2(self, components: V2Component | list[Any]) -> Any:
            root_payloads, files = self._bot._prepare_v2(components)
            if not self.is_interaction:
                raise RuntimeError("update_v2 is only available inside component interactions.")
            data: dict[str, Any] = {"flags": IS_COMPONENTS_V2, "components": root_payloads}

            if not self.has_responded:
                route = Route(
                    "POST",
                    "/interactions/{interaction_id}/{interaction_token}/callback",
                    interaction_id=self._raw.id,
                    interaction_token=self._raw.token,
                )
                result = await self._bot._http_send_v2(route, {"type": 7, "data": data}, files)
                self._responded = True
                return result

            self._deferred_update = False
            self._deferred = False
            route = Route(
                "PATCH",
                "/webhooks/{application_id}/{interaction_token}/messages/@original",
                application_id=self._bot.client.application_id,
                interaction_token=self._raw.token,
            )
            return await self._bot._http_send_v2(route, data, files)

        async def show_modal(self, modal: ModalDef) -> None:
            if not self.is_interaction:
                raise RuntimeError("show_modal is only available inside interactions.")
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
        return val

    def _match_handler(
        persistent: dict[str, Any],
        inline: OrderedDict[str, Any],
        custom_id: str,
    ) -> Any | None:
        if custom_id in persistent:
            return persistent[custom_id]
        # Prefer the longest matching wildcard prefix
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

    class BotWrapper:
        def __init__(
            self,
            prefix: str = "!",
            opts: dict[str, Any] | bool = False,
            existing_client: Any = None,
        ) -> None:
            # Backward compatibility: bool enables message_content
            if isinstance(opts, bool):
                config: dict[str, Any] = {"intents": {"message_content": opts}}
            else:
                config = opts or {}
                intent_opts = config.get("intents", config)
                config = {**config, "intents": intent_opts}

            self._owns_client = existing_client is None
            if self._owns_client:
                intents = discord.Intents.default()
                intent_opts = config.get("intents", {})
                if intent_opts.get("message_content"):
                    intents.message_content = True
                    print("[lun:warn] Privileged intent 'message_content' enabled. Ensure it is toggled on in the Discord Developer Portal.")
                if intent_opts.get("members"):
                    intents.members = True
                    print("[lun:warn] Privileged intent 'members' enabled. Ensure it is toggled on in the Discord Developer Portal.")
                self.client = commands.Bot(command_prefix=prefix, intents=intents)
            else:
                self.client = existing_client

            self.validate_v2: bool = bool(config.get("validate_v2", True))
            self.max_inline_callbacks: int = int(config.get("max_inline_callbacks", MAX_INLINE_CALLBACKS))

            self.handlers: dict[str, list[LunFunction]] = {}
            self.button_handlers: dict[str, Any] = {}
            self.select_handlers: dict[str, Any] = {}
            self.modal_handlers: dict[str, Any] = {}
            self._inline_buttons: OrderedDict[str, Any] = OrderedDict()
            self._inline_selects: OrderedDict[str, Any] = OrderedDict()
            self._inline_modals: OrderedDict[str, Any] = OrderedDict()
            self._cooldowns: dict[str, float] = {}
            self._loop_specs: list[tuple[float, Any]] = []
            self._loop_tasks: list[asyncio.Task[Any]] = []
            self._loops_started: bool = False
            self._in_error_handler: bool = False
            self.sync_guild_id: str | int | None = None
            self.started_at: float = time.time()
            self.user: str = str(self.client.user) if getattr(self.client, "user", None) else ""

            async def _on_ready() -> None:
                self.user = str(self.client.user)
                self._start_loops()
                await self._emit("ready", [])

            async def _on_message(message: discord.Message) -> None:
                await self._emit("message", [MessageWrapper(message, self)])
                if self._owns_client:
                    await self.client.process_commands(message)

            async def _on_message_edit(before: discord.Message, after: discord.Message) -> None:
                await self._emit("message_edit", [MessageWrapper(before, self), MessageWrapper(after, self)])

            async def _on_message_delete(message: discord.Message) -> None:
                await self._emit("message_delete", [MessageWrapper(message, self)])

            async def _on_member_join(member: discord.Member) -> None:
                await self._emit("member_join", [UserWrapper(member, self)])

            async def _on_member_remove(member: discord.Member) -> None:
                await self._emit("member_remove", [UserWrapper(member, self)])

            async def _on_raw_reaction_add(payload: discord.RawReactionActionEvent) -> None:
                await self._emit("reaction_add", [ReactionEventWrapper(payload, self)])

            async def _on_command_error(ctx: commands.Context, error: commands.CommandError) -> None:
                await self._handle_error(error, ContextWrapper(ctx, self))

            async def _on_interaction(interaction: discord.Interaction) -> None:
                await self._emit("interaction", [ContextWrapper(interaction, self)])
                data = interaction.data or {}
                if interaction.type == discord.InteractionType.component:
                    cid = str(data.get("custom_id", ""))
                    ctype = data.get("component_type")
                    if ctype == 2:
                        cb = _match_handler(self.button_handlers, self._inline_buttons, cid)
                        if cb:
                            await self._safe_call(cb, [ContextWrapper(interaction, self, custom_id=cid)])
                    elif ctype in (3, 5, 6, 7, 8):
                        cb = _match_handler(self.select_handlers, self._inline_selects, cid)
                        if cb:
                            vals = [str(v) for v in data.get("values", [])]
                            await self._safe_call(cb, [ContextWrapper(interaction, self, custom_id=cid, values=vals)])
                elif interaction.type == discord.InteractionType.modal_submit:
                    cid = str(data.get("custom_id", ""))
                    fields: dict[str, str] = {}
                    for row in data.get("components", []):
                        # Support both ActionRow (type 1) and Label wrapper (type 18)
                        if "component" in row and isinstance(row["component"], dict):
                            comp = row["component"]
                            if "custom_id" in comp:
                                fields[comp["custom_id"]] = str(comp.get("value", ""))
                        for comp in row.get("components", []):
                            if "custom_id" in comp:
                                fields[comp["custom_id"]] = str(comp.get("value", ""))
                    cb = _match_handler(self.modal_handlers, self._inline_modals, cid)
                    if cb:
                        await self._safe_call(cb, [ContextWrapper(interaction, self, custom_id=cid, fields=fields)])

            # Use add_listener so host bot events are never overwritten in plugin mode
            self.client.add_listener(_on_ready, "on_ready")
            self.client.add_listener(_on_message, "on_message")
            self.client.add_listener(_on_message_edit, "on_message_edit")
            self.client.add_listener(_on_message_delete, "on_message_delete")
            self.client.add_listener(_on_member_join, "on_member_join")
            self.client.add_listener(_on_member_remove, "on_member_remove")
            self.client.add_listener(_on_raw_reaction_add, "on_raw_reaction_add")
            self.client.add_listener(_on_command_error, "on_command_error")
            self.client.add_listener(_on_interaction, "on_interaction")

        def _start_loops(self) -> None:
            if not self._loops_started:
                self._loops_started = True
                for interval, fn in self._loop_specs:
                    self._loop_tasks.append(asyncio.create_task(self._run_loop(interval, fn)))

        def _put_lru(self, cache: OrderedDict[str, Any], key: str, value: Any) -> None:
            cache[key] = value
            cache.move_to_end(key)
            while len(cache) > self.max_inline_callbacks:
                cache.popitem(last=False)

        def _register_inline_modal(self, cid: str, cb: Any) -> None:
            self._put_lru(self._inline_modals, cid, cb)

        def _prepare_v2(self, components: V2Component | list[Any]) -> tuple[list[dict[str, Any]], list[str]]:
            items = components if isinstance(components, list) else [components]
            payloads, btn_cbs, sel_cbs, files = _collect_children(items, allow_text_coerce=True)
            if self.validate_v2:
                validate_v2_payload(payloads)
            for cid, cb in btn_cbs.items():
                self._put_lru(self._inline_buttons, cid, cb)
            for cid, cb in sel_cbs.items():
                self._put_lru(self._inline_selects, cid, cb)
            return payloads, files

        async def _http_send_v2(self, route: Route, payload: dict[str, Any], file_paths: list[str]) -> Any:
            if not file_paths:
                return await self.client.http.request(route, json=payload)

            discord_files: list[discord.File] = []
            try:
                for raw_path in file_paths:
                    p = Path(raw_path)
                    resolved = p if p.is_absolute() else (interp.base_dir / p)
                    if not resolved.exists():
                        raise FileNotFoundError(f"Attachment file not found: {resolved}")
                    discord_files.append(discord.File(str(resolved)))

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
                return await self.client.http.request(route, form=form_data, files=discord_files)
            finally:
                for df in discord_files:
                    df.close()

        async def _send_channel_v2(
            self,
            channel_id: int,
            payloads: list[dict[str, Any]],
            file_paths: list[str],
            reply_to: int | None = None,
        ) -> Any:
            route = Route("POST", "/channels/{channel_id}/messages", channel_id=channel_id)
            body: dict[str, Any] = {"flags": IS_COMPONENTS_V2, "components": payloads}
            if reply_to is not None:
                body["message_reference"] = {"message_id": reply_to}
            return await self._http_send_v2(route, body, file_paths)

        async def _run_loop(self, interval: float, fn: Any) -> None:
            await self.client.wait_until_ready()
            while not self.client.is_closed():
                await self._safe_call(fn, [])
                await asyncio.sleep(max(1.0, float(interval)))

        def check_cooldown(self, key: str, seconds: float) -> float:
            """Return 0.0 and start cooldown if ready, else return remaining seconds."""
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

        def register_event(self, event: str, handler: LunFunction, spec_args: list[Any] | None = None) -> None:
            spec_args = spec_args or []
            if event == "command":
                cmd_name = str(spec_args[0])
                @self.client.command(name=cmd_name)
                async def _prefix_cmd(ctx: commands.Context, *args: str) -> None:
                    await self._safe_call(handler, [ContextWrapper(ctx, self), *args])
            elif event == "slash":
                s_name = str(spec_args[0])
                s_desc = str(spec_args[1]) if len(spec_args) > 1 and spec_args[1] else "lun slash command"
                s_opts = spec_args[2] if len(spec_args) > 2 and isinstance(spec_args[2], dict) else {}
                self._register_slash(s_name, s_desc, s_opts, handler)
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

        def _register_slash(self, name: str, description: str, options: dict[str, Any], handler: LunFunction) -> None:
            normalized = name.lower()
            if not _DISCORD_CMD_NAME_RE.match(normalized):
                raise ValueError(f"Invalid slash command name: {name!r} (lowercase letters, digits, '-' or '_', 1-32 chars).")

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

            for opt_name, cfg in options.items():
                if not isinstance(cfg, dict):
                    cfg = {"type": str(cfg)}
                if cfg.get("required", True):
                    required_items.append((opt_name, cfg))
                else:
                    optional_items.append((opt_name, cfg))

            # Discord requires all required slash options before optional options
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

            self.client.tree.add_command(
                app_commands.Command(name=normalized, description=str(description)[:100], callback=_callback)
            )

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

        async def webhook(self, url: str, content: str | None = None, opts: dict[str, Any] | None = None) -> None:
            import aiohttp
            opts = opts or {}
            async with aiohttp.ClientSession() as session:
                wh = discord.Webhook.from_url(url, session=session)
                kwargs: dict[str, Any] = {}
                if content is not None:
                    kwargs["content"] = str(content)
                if opts.get("username"):
                    kwargs["username"] = str(opts["username"])
                if opts.get("avatar_url"):
                    kwargs["avatar_url"] = str(opts["avatar_url"])
                if opts.get("embed"):
                    kwargs["embed"] = opts["embed"]
                if opts.get("embeds"):
                    kwargs["embeds"] = opts["embeds"]
                await wh.send(**kwargs)

        async def close(self) -> None:
            for task in self._loop_tasks:
                task.cancel()
            if self._owns_client:
                await self.client.close()

        async def start(self, token: str | None, sync_guild_id: str | int | None = None) -> None:
            if not self._owns_client:
                if self.client.is_ready():
                    self._start_loops()
                print("[lun] Attached to host discord.py bot — skipping bot.start().")
                return
            if not token:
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
                    await self.client.start(token)
            finally:
                for task in self._loop_tasks:
                    task.cancel()
                if self._loop_tasks:
                    await asyncio.gather(*self._loop_tasks, return_exceptions=True)

    ui_namespace = {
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
        "button": ui_button,
        "link_button": ui_link_button,
        "select": ui_select,
        "user_select": lambda placeholder, opts=None: _entity_select(5, placeholder, opts),
        "role_select": lambda placeholder, opts=None: _entity_select(6, placeholder, opts),
        "mentionable_select": lambda placeholder, opts=None: _entity_select(7, placeholder, opts),
        "channel_select": lambda placeholder, opts=None: _entity_select(8, placeholder, opts),
        "modal": ui_modal,
        "input": ui_input,
        "embed": ui_embed,
    }

    return {
        "bot": lambda prefix="!", opts=False: BotWrapper(
            prefix,
            opts,
            existing_client=interp._attached_discord_bot,
        ),
        "ui": ui_namespace,
        "has_native_v2": hasattr(discord.ui, "LayoutView"),
        "IS_COMPONENTS_V2": IS_COMPONENTS_V2,
        "validate_v2": validate_v2_payload,
    }
