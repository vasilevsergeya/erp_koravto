"""Validate the editor's JSON tree. Images reference the task's own attachment IDs."""

import json
import re

from fastapi import HTTPException

BLOCKS = {
    "paragraph",
    "heading",
    "blockquote",
    "bulletList",
    "orderedList",
    "codeBlock",
    "horizontalRule",
    "taskImage",
}
INLINE = {"text", "hardBreak"}
CHILDREN = {
    "doc": BLOCKS,
    "blockquote": BLOCKS,
    "listItem": BLOCKS,
    "bulletList": {"listItem"},
    "orderedList": {"listItem"},
    "paragraph": INLINE,
    "heading": INLINE,
    "codeBlock": {"text"},
}
MARKS = {"bold", "italic", "underline", "strike", "code", "small", "textStyle", "link"}


def validate_document(doc, attachment_ids):
    if doc is None:
        return
    invalid = HTTPException(422, "Проверьте формат описания и вложенные картинки")
    if len(json.dumps(doc, ensure_ascii=False)) > 500_000:
        raise HTTPException(422, "Слишком сложное форматирование описания")
    length = 0

    def walk(node, allowed, depth):
        nonlocal length
        if not isinstance(node, dict) or depth > 30:
            raise invalid
        kind = node.get("type")
        attrs = node.get("attrs", {})
        children = node.get("content", [])
        marks = node.get("marks", [])
        if (
            not isinstance(kind, str)
            or kind not in allowed
            or not isinstance(attrs, dict)
            or not isinstance(children, list)
            or not isinstance(marks, list)
            or node.keys() - {"type", "attrs", "content", "marks", "text"}
            or any(isinstance(v, (list, dict)) for v in attrs.values())
            or (
                kind in ("doc", "blockquote", "listItem", "bulletList", "orderedList")
                and not children
            )
        ):
            raise invalid
        if kind == "text":
            if not isinstance(node.get("text"), str) or not node["text"]:
                raise invalid
            length += len(node["text"])
            if length > 20_000:
                raise HTTPException(422, "В описании допустимо до 20 000 символов")
        elif "text" in node:
            raise invalid
        if kind == "heading" and attrs.get("level") not in range(1, 7):
            raise invalid
        if kind == "taskImage" and (
            set(attrs) != {"fileId"} or attrs["fileId"] not in attachment_ids
        ):
            raise invalid
        for mark in marks:
            if not isinstance(mark, dict) or mark.keys() - {"type", "attrs"}:
                raise invalid
            name, props = mark.get("type"), mark.get("attrs", {})
            if (
                not isinstance(name, str)
                or name not in MARKS
                or not isinstance(props, dict)
                or any(isinstance(v, (list, dict)) for v in props.values())
            ):
                raise invalid
            if name == "link" and not re.match(
                r"^(https?://|mailto:|/\?client=)", str(props.get("href")), re.I
            ):
                raise invalid
            if name == "textStyle" and not re.fullmatch(
                r"#[0-9A-Fa-f]{6}|rgb\(\d{1,3}, ?\d{1,3}, ?\d{1,3}\)", str(props.get("color"))
            ):
                raise invalid
        for child in children:
            walk(child, CHILDREN.get(kind, set()), depth + 1)

    walk(doc, {"doc"}, 0)
