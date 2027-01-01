"""Image attachments: validation and multimodal content parts.

Images travel to the provider as OpenAI-style ``image_url`` content parts
with a base64 data URL.  Everything here is stdlib-only: the browser (or
the CLI file reader) supplies bytes, this module checks the real magic
bytes against the claimed type and enforces the caps before anything is
stored in history or sent to a model.

Caps: at most MAX_IMAGES per message, MAX_IMAGE_BYTES each,
MAX_TOTAL_IMAGE_BYTES combined.  Stored history keeps a smaller copy:
data URLs longer than MAX_STORED_IMAGE_CHARS are replaced by a text note
when a conversation is persisted (the live session keeps the full image;
after a reload the note is what the model sees).  Timeline thumbnails
are capped separately so the chat file stays small.
"""

import base64
import binascii
import os

MAX_IMAGES = 4
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 10 * 1024 * 1024
# ~512 KB of image bytes once base64-encoded.
MAX_STORED_IMAGE_CHARS = 700_000
# ~150 KB of image bytes; bigger images show as a name chip in history.
MAX_THUMBNAIL_CHARS = 200_000
# Internal compaction estimate per image (never displayed; the displayed
# budget is exact provider usage).
IMAGE_TOKEN_ESTIMATE = 1_000

MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
ALLOWED_MIMES = frozenset(MIME_BY_EXT.values())

_MAGIC = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    # WebP is RIFF....WEBP; checked specially below.
}


def _magic_ok(mime, data):
    if mime == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return any(data.startswith(m) for m in _MAGIC.get(mime, ()))


def _clean_name(name, mime):
    name = os.path.basename(str(name or "").replace("\\", "/")).strip()
    name = " ".join(name.split())
    if not name:
        ext = next((e for e, m in MIME_BY_EXT.items() if m == mime), ".png")
        name = "image" + ext
    if len(name) > 160:
        name = name[:155] + "…"
    return name


def validate_image(name, data_url):
    """Validate one data-URL image; return a normalised dict.

    Raises ValueError with a Persian, user-facing message.  The claimed
    MIME type must match the actual magic bytes, so a renamed executable
    or a text file cannot sneak through as an image.
    """
    if not isinstance(data_url, str) or not data_url.startswith("data:"):
        raise ValueError("تصویر ضمیمه معتبر نیست.")
    header, sep, payload = data_url.partition(",")
    if not sep or not header.endswith(";base64"):
        raise ValueError("تصویر ضمیمه معتبر نیست.")
    mime = header[len("data:"):-len(";base64")].strip().lower()
    if mime not in ALLOWED_MIMES:
        raise ValueError(
            "فقط تصویرهای png و jpg و webp و gif قابل ضمیمه‌کردن‌اند.")
    # Cheap size gate before decoding megabytes of base64.
    if len(payload) > (MAX_IMAGE_BYTES * 4 // 3) + 1024:
        raise ValueError(
            f"حجم تصویر بیش از حد مجاز است "
            f"(حداکثر {MAX_IMAGE_BYTES // (1024 * 1024)} مگابایت).")
    try:
        data = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("تصویر ضمیمه معتبر نیست.") from None
    if not data:
        raise ValueError("تصویر ضمیمه خالی است.")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(
            f"حجم تصویر بیش از حد مجاز است "
            f"(حداکثر {MAX_IMAGE_BYTES // (1024 * 1024)} مگابایت).")
    if not _magic_ok(mime, data):
        raise ValueError("محتوای فایل با نوع تصویر آن نمی‌خواند.")
    return {"name": _clean_name(name, mime), "mime": mime,
            "data_url": f"data:{mime};base64,{payload}",
            "size": len(data)}


def validate_images(raw_images):
    """Validate a list of {name, data_url} dicts with count/total caps."""
    if raw_images is None:
        return []
    if not isinstance(raw_images, list):
        raise ValueError("فهرست تصویرهای ضمیمه معتبر نیست.")
    if len(raw_images) > MAX_IMAGES:
        raise ValueError(f"حداکثر {MAX_IMAGES} تصویر می‌توانید ضمیمه کنید.")
    images = []
    total = 0
    for raw in raw_images:
        if not isinstance(raw, dict):
            raise ValueError("ساختار تصویر ضمیمه معتبر نیست.")
        image = validate_image(raw.get("name"), raw.get("data_url"))
        total += image["size"]
        if total > MAX_TOTAL_IMAGE_BYTES:
            raise ValueError("حجم مجموع تصویرهای ضمیمه بیش از حد مجاز است.")
        images.append(image)
    return images


def load_image_file(path):
    """Read an image file from disk (CLI /image); return a validated dict."""
    ext = os.path.splitext(str(path))[1].lower()
    mime = MIME_BY_EXT.get(ext)
    if mime is None:
        raise ValueError(
            "only png, jpg, jpeg, webp and gif images can be attached")
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise ValueError(f"cannot read image: {e}") from None
    if size > MAX_IMAGE_BYTES:
        raise ValueError(
            f"image is too large (max {MAX_IMAGE_BYTES // (1024 * 1024)} MB)")
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_IMAGE_BYTES + 1)
    except OSError as e:
        raise ValueError(f"cannot read image: {e}") from None
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(
            f"image is too large (max {MAX_IMAGE_BYTES // (1024 * 1024)} MB)")
    if not _magic_ok(mime, data):
        raise ValueError("file content does not match its image type")
    payload = base64.b64encode(data).decode("ascii")
    return {"name": _clean_name(os.path.basename(str(path)), mime),
            "mime": mime, "data_url": f"data:{mime};base64,{payload}",
            "size": len(data)}


def content_parts(text, images):
    """Build multimodal user content: one text part + image_url parts."""
    parts = [{"type": "text", "text": text or "(see attached image)"}]
    for image in images:
        parts.append({"type": "image_url",
                      "image_url": {"url": image["data_url"]}})
    return parts


def is_image_part(part):
    return isinstance(part, dict) and part.get("type") == "image_url"


def message_has_images(message):
    content = message.get("content") if isinstance(message, dict) else None
    return isinstance(content, list) and any(is_image_part(p) for p in content)


def messages_have_images(messages):
    return any(message_has_images(m) for m in messages or [])


def text_of(content):
    """Plain text of a message content (str or multimodal parts)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(p.get("text") or "") for p in content
                         if isinstance(p, dict) and p.get("type") == "text")
    return ""


def strip_images(messages, note="[image omitted]"):
    """Replace image parts with a text note, in place; return the count.

    Used when the provider has no vision (so the conversation can
    continue instead of failing every later turn) and by compaction.
    A message left with a single text part collapses back to a string.
    """
    stripped = 0
    for message in messages or []:
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        if not any(is_image_part(p) for p in content):
            continue
        parts = []
        for part in content:
            if is_image_part(part):
                stripped += 1
                parts.append({"type": "text", "text": note})
            else:
                parts.append(part)
        if len(parts) == 1 and parts[0].get("type") == "text":
            message["content"] = parts[0].get("text") or ""
        else:
            message["content"] = parts
    return stripped


def stored_messages(messages):
    """Copy of messages safe to persist: oversized image payloads capped.

    Images whose data URL fits MAX_STORED_IMAGE_CHARS stay (so a resumed
    conversation still shows them to the model); larger ones become a
    note.  The live list is not touched.
    """
    out = []
    for message in messages or []:
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list) \
                or not any(is_image_part(p) for p in content):
            out.append(message)
            continue
        parts = []
        for part in content:
            if is_image_part(part):
                url = str((part.get("image_url") or {}).get("url") or "")
                if len(url) > MAX_STORED_IMAGE_CHARS:
                    parts.append({"type": "text", "text":
                                  "[image omitted from stored history: "
                                  "too large to keep]"})
                    continue
            parts.append(part)
        copied = dict(message)
        if len(parts) == 1 and parts[0].get("type") == "text":
            copied["content"] = parts[0].get("text") or ""
        else:
            copied["content"] = parts
        out.append(copied)
    return out


def thumbnail_of(image):
    """Data URL small enough to keep in the timeline, else None."""
    url = image.get("data_url") or ""
    return url if len(url) <= MAX_THUMBNAIL_CHARS else None
