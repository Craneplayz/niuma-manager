"""Generation shape only; exact evidence and business rules remain in compiler."""

from .time_validation import normalized_time_schema
from contracts.mail_import import is_import
from . import mail_rules

def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def draft_schema(record, *, historical=False):
    text = {"type": "string"}
    strings = {"type": "array", "items": text}
    reference = _object({"input_id": text, "quote": text})
    nullable_reference = {"anyOf": [{"type": "null"}, reference]}
    course = {"anyOf": [{"type": "null"}, _object({"value": text, "input_id": text, "quote": text})]}
    # Metadata is copied by the compiler. Do not ask the model to invent a quote
    # for a course that is provided outside the original text.
    if not historical and record.get("course_or_project") is not None:
        course = {"type": "null"}
    kinds = ["deadline", "reference", "urgency"]
    if record.get("quick_reference"):
        kinds.extend(("event_start", "event_end"))
    task = _object({
        "title": text, "description": text, "prerequisites": strings,
        "notice_type": {"type": "string", "enum": ["create", "update", "postpone", "cancel", "uncertain"]},
        "target": nullable_reference, "course": course,
        "evidence": {"type": "array", "items": reference},
        "times": {"type": "array", "items": _object({"input_id": text, "quote": text,
                                                        "kind": {"type": "string", "enum": kinds},
                                                        "normalized": normalized_time_schema(record.get("quick_reference"))})},
        "review_reasons": strings,
        "relevance": _object({
            "state": {"type": "string", "enum": ["current", "ongoing", "historical", "uncertain"]},
            "reason": text, "evidence": {"type": "array", "items": reference},
        }),
    })
    windows = (record.get("quick_reference") or {}).get("daily_windows")
    if windows:
        task["properties"]["repeat_window"] = {"enum": [None, *windows]}
        if not historical:
            task["required"].append("repeat_window")
    schema = _object({"tasks": {"type": "array", "items": task}})
    if is_import(record):
        mail_rules.schema(task, (record.get("upstream_hints") or {}).get("header_type"), record.get("mail_relative_dates"))
        schema["properties"]["excluded_types"] = {"type": "array", "items": {"enum": list(mail_rules.TYPES)}}
        if not historical:
            schema["required"].append("excluded_types")
    elif historical:
        task['required'].remove('relevance')
    spans = record.get('evidence_catalog')
    if spans is not None:
        # This catalog is built by the adapter, not accepted as user authority.
        def indexed(node):
            if isinstance(node, list):
                for item in node: indexed(item)
            elif isinstance(node, dict):
                props = node.get('properties', {})
                if 'input_id' in props and 'quote' in props:
                    props.pop('input_id'); props.pop('quote')
                    props['span_id'] = dict(type='string', enum=list(spans)) if spans else {'not': {}}
                    node['required'] = list(props)
                for value in node.values(): indexed(value)
        indexed(schema)
    return schema
